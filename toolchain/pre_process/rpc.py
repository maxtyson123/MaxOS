#!/usr/bin/env python3
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple, Dict


# TODO: move to mcc

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent.parent

# TYPE CONVERSIONS
TYPE_MAP = {
    "bool" : "bool",
    "uint32": "uint32_t",
    "uint64": "uint64_t",
    "int32": "int32_t",
    "int64": "int64_t",
    "string": "mstring",#"const char*",
    "void": "void",
    "bytes": "MaxOS::common::ByteSpan",
}

PUSH_FUNC_MAP = {
    "bool": "push_bool",
    "uint32": "push_uint32",
    "uint64": "push_uint64",
    "int32": "push_int32",
    "int64": "push_int64",
    "mstring": "push_string",
    "bytes": "push_bytes",
}

GET_FUNC_MAP = {
    "bool": "get_bool",
    "uint32": "get_uint32",
    "uint64": "get_uint64",
    "int32": "get_int32",
    "int64": "get_int64",
    "mstring": "get_string",
    "bytes": "get_bytes",
}

RPC_FLAGS_MAP = {
    "urgent": "(size_t)RPCMEssageFlags::URGENT",
    "oneway": "(size_t)RPCMEssageFlags::ONE_WAY",
    "descriptor_as_data": "(size_t)RPCMEssageFlags::DESCRIPTOR_AS_DATA",
}

CPP_TO_IDL = {
    "bool": "bool",
    "uint32_t": "uint32",
    "uint64_t": "uint64",
    "int32_t": "int32",
    "int64_t": "int64",
    "string": "mstring",
    "MaxOS::common::ByteSpan": "bytes",
    "MaxOS::common::byte_span_t": "bytes",
    "byte_span_t": "bytes",
    "ByteSpan": "bytes",
}

# CLASSES
@dataclass
class Argument:
    type_idl: str
    name: str
    direction: str = "in"

    @property
    def type_cpp(self) -> str:
        return TYPE_MAP.get(self.type_idl, self.type_idl)

    @property
    def push_func(self) -> str:
        return PUSH_FUNC_MAP.get(self.type_idl, "")

    @property
    def get_func(self) -> str:
        return GET_FUNC_MAP.get(self.type_idl, "")

@dataclass
class Event:
    name: str
    args: List[Argument]

@dataclass
class RpcMethod:
    name: str
    args: List[Argument]
    return_types: List[str]
    flags: List[str]

    @property
    def is_multireturn(self) -> bool:
        return len(self.return_types) > 1

    @property
    def cpp_return_type(self) -> str:
        if self.is_multireturn:
            return f"{self.name}_result_t"

        # No return or explicit void
        if not self.return_types:
            return "void"
        rt = self.return_types[0].strip()

        if rt.lower() == "void":
            return "void"

        if rt in TYPE_MAP:
            return TYPE_MAP[rt]
        if rt.lower() in TYPE_MAP:
            return TYPE_MAP[rt.lower()]

        return rt

@dataclass
class RpcService:
    name: str
    package: str
    version: str
    path_raw: str
    clean_path: str
    functions: List[RpcMethod]
    events: List[Event]
    source_file: Path
    class_header: Optional[str] = None
    class_name: Optional[str] = None
    service_pattern: Optional[str] = None
    namespace: Optional[str] = None
    extra_includes: List[str] = field(default_factory=list)


@dataclass
class StructField:
    cpp_type: str
    name: str
    count: int = 1


RPC_STRUCTS = {}
RPC_ENUMS = {}
RPC_CONSTANTS = {}

# HELPERS
def log(msg):
    print(f"[rpcgen] {msg}")

def idl_to_cpp(idl_type):
    return TYPE_MAP.get(idl_type, idl_type)

def normalize_pointer_spacing(t: str) -> str:
    """
    Normalize spacing for pointer tokens so that 'char *', 'char * const' etc.
    become 'char*' (keeping the '*' attached). Preserve '*' so pointer information
    can be detected by cpp_type_to_idl.
    """
    if not t:
        return t
    s = t.strip()
    s = re.sub(r'\s*\*\s*', '*', s)
    s = re.sub(r'\s+', ' ', s)
    return s.strip()

def cpp_type_to_idl(t: str) -> str:

    # Get the base type
    t = t.strip()
    t = re.sub(r'\bconst\b', 'const', t)
    t = re.sub(r'\bconst\b\s*', '', t)
    t = t.replace('&', '').strip()
    t = normalize_pointer_spacing(t)

    if t in CPP_TO_IDL:
        return CPP_TO_IDL[t]

    if re.search(r'char\*$', t) or re.search(r'\bstd::string\b', t) or t.endswith("string"):
        return "mstring"
    if "string" in t:
        return "mstring"

    # integer patterns
    if re.match(r'^(uint32(_t)?|unsigned\s+int)$', t) or 'uint32_t' in t:
        return "uint32"
    if re.match(r'^(uint64(_t)?|unsigned\s+long)$', t) or 'uint64_t' in t:
        return "uint64"
    if re.match(r'^(int32(_t)?|int)$', t) or 'int32_t' in t:
        return "int32"
    if re.match(r'^(int64(_t)?|long)$', t) or 'int64_t' in t:
        return "int64"

    # void or empty -> void
    if t == '' or t.lower() == 'void':
        return "void"

    return t

def sanitize_cpp_type(t: str) -> str:
    if not t:
        return "void"
    return t.strip()

def default_cpp_value_expr(cpp_type: str) -> str:
    t = cpp_type.strip()
    if "*" in t:
        return "nullptr"
    return f"{t}()"

def arg_decl_list(args: List[Argument]) -> str:
    return ", ".join([f"{idl_to_cpp(a.type_idl)} {a.name}" for a in args])

def service_uses_bytes(service: RpcService) -> bool:

    for function in service.functions:

        if any(arg.type_idl == "bytes" for arg in function.args):
            return True

        if any(cpp_type_to_idl(t) == "bytes" for t in function.return_types):
            return True

    for event in service.events:

        if any(arg.type_idl == "bytes" for arg in event.args):
            return True

    return False

def start_header(lines: List[str], gaurd: str):
    lines.append("#ifndef " + gaurd)
    lines.append("#define " + gaurd)
    lines.append("")

def end_header(lines: List[str], gaurd: str):
    lines.append("")
    lines.append("#endif // " + gaurd)

def add_lines(line: str, files: List[List[str]]):
    for f in files:
        f.append(line)

def add_extra_includes(lines: List[str], includes: List[str]):
    for inc in dict.fromkeys(includes):
        lines.append(f"#include {inc}")


def normalize_rpc_cpp_type(cpp_type: str) -> str:
    cpp_type = re.sub(r"\b(const|volatile)\b", "", cpp_type)
    cpp_type = cpp_type.replace("&", "").strip()
    cpp_type = re.sub(r"\s*\*\s*", "*", cpp_type)
    return re.sub(r"\s+", " ", cpp_type).strip()


def enclosing_namespace(source: str, pos: int) -> str:
    """Namespace (e.g. 'LibDriver::HardwareCommunication') that position `pos` is inside."""
    stack = []
    for m in re.finditer(r"\bnamespace\s+([\w:]+)\s*\{|\{|\}", source[:pos]):
        token = m.group(0)
        if token == "}":
            if stack:
                stack.pop()
        elif token == "{":
            stack.append(None)          # struct/enum/function body
        else:
            stack.append(m.group(1))    # namespace X {
    return "::".join(name for name in stack if name)


def parse_rpc_structs(include_dir: Path):
    """Read typedef-struct and enum declarations from a library's headers."""
    structs = {}
    enums = {}
    constants = {}
    sources = []

    if not include_dir.exists():
        return structs, enums, constants

    for header in include_dir.rglob("*.h"):
        try:
            source = header.read_text()
        except OSError:
            continue

        source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
        source = re.sub(r"//.*", "", source)
        sources.append(source)

        for match in re.finditer(
            r"\bconstexpr\s+[\w:<>]+\s+(\w+)\s*=\s*(\d+)\s*;",
            source,
        ):
            constants[match.group(1)] = int(match.group(2))

        for match in re.finditer(
            r"\benum(?:\s+class)?\s+(\w+)(?:\s*:\s*[\w:]+)?\s*\{",
            source,
        ):
            ns = enclosing_namespace(source, match.start())
            enums[match.group(1)] = f"{ns}::{match.group(1)}" if ns else match.group(1)

    struct_pattern = re.compile(
        r"\btypedef\s+struct\b([^{}]*)\{([^{}]*)\}\s*(\w+)\s*;",
        re.S,
    )

    for source in sources:
        for match in struct_pattern.finditer(source):
            prefix, body, alias = match.groups()
            tag_words = re.findall(r"\b[A-Za-z_]\w*\b", prefix)
            tag = tag_words[-1] if tag_words else None
            fields = []

            for declaration in body.split(";"):
                declaration = declaration.strip()
                if not declaration:
                    continue

                array = re.search(r"\[\s*(\w+)\s*\]", declaration)
                count = 1
                if array:
                    count_name = array.group(1)
                    if count_name.isdigit():
                        count = int(count_name)
                    elif count_name in constants:
                        count = constants[count_name]
                    else:
                        raise ValueError(
                            f"Unknown array size '{count_name}' in struct '{alias}'"
                        )
                    declaration = (
                        declaration[:array.start()] + declaration[array.end():]
                    )

                # Bitfields are transmitted as their declared underlying type.
                declaration = re.sub(r"\s*:\s*\d+\s*$", "", declaration)
                field = re.fullmatch(r"(.+?)\s+([A-Za-z_]\w*)", declaration)
                if not field:
                    continue

                cpp_type = normalize_rpc_cpp_type(field.group(1))
                field_name = field.group(2)
                fields.append(StructField(cpp_type, field_name, count))

            structs[alias] = fields
            if tag:
                structs[tag] = fields

    return structs, enums, constants


def find_rpc_struct(cpp_type: str):
    cpp_type = normalize_rpc_cpp_type(cpp_type)
    if "*" in cpp_type:
        return None
    short_name = cpp_type.split("::")[-1]
    return RPC_STRUCTS.get(cpp_type, RPC_STRUCTS.get(short_name))


def rpc_scalar_codec(cpp_type: str):
    """Return (wire C++ type, push method, get method) for supported scalars."""
    cpp_type = normalize_rpc_cpp_type(cpp_type)
    short_name = cpp_type.split("::")[-1]

    # Byte spans are already a supported length+data RPC value. Do not send
    # their internal pointer as a struct field.
    if short_name in ("byte_span_t", "ByteSpan"):
        return None, "push_bytes", "get_bytes"

    integer_types = {
        "uint8_t": ("uint32_t", "push_uint32", "get_uint32"),
        "uint16_t": ("uint32_t", "push_uint32", "get_uint32"),
        "int8_t": ("int32_t", "push_int32", "get_int32"),
        "int16_t": ("int32_t", "push_int32", "get_int32"),
        "unsigned": ("uint32_t", "push_uint32", "get_uint32"),
        "unsigned int": ("uint32_t", "push_uint32", "get_uint32"),
        "unsigned short": ("uint32_t", "push_uint32", "get_uint32"),
        "unsigned char": ("uint32_t", "push_uint32", "get_uint32"),
        "short": ("int32_t", "push_int32", "get_int32"),
        "signed char": ("int32_t", "push_int32", "get_int32"),
        "size_t": ("uint64_t", "push_uint64", "get_uint64"),
        "uintptr_t": ("uint64_t", "push_uint64", "get_uint64"),
    }
    if cpp_type in integer_types:
        return integer_types[cpp_type]

    # Enum fields are represented as uint32 and cast back on receipt.
    if short_name in RPC_ENUMS:
        return "uint32_t", "push_uint32", "get_uint32"

    idl_type = cpp_type_to_idl(cpp_type)
    push_fn = PUSH_FUNC_MAP.get(idl_type)
    get_fn = GET_FUNC_MAP.get(idl_type)
    if not push_fn or not get_fn:
        return None

    wire_types = {
        "bool": "bool",
        "uint32": "uint32_t",
        "uint64": "uint64_t",
        "int32": "int32_t",
        "int64": "int64_t",
        "mstring": None,
        "bytes": None,
    }
    return wire_types.get(idl_type), push_fn, get_fn


def emit_rpc_push(lines, container: str, access: str, expression: str,
                  cpp_type: str, stack=()):
    """Flatten a scalar or struct into sequential ArgList push calls."""
    fields = find_rpc_struct(cpp_type)
    if fields is not None:
        struct_name = normalize_rpc_cpp_type(cpp_type)
        if struct_name in stack:
            raise ValueError(f"Recursive RPC struct '{struct_name}'")

        count = 0
        for field in fields:
            for index in range(field.count):
                member = f"{expression}.{field.name}"
                if field.count > 1:
                    member += f"[{index}]"
                used = emit_rpc_push(
                    lines, container, access, member, field.cpp_type,
                    stack + (struct_name,),
                )
                if used is None:
                    raise ValueError(
                        f"Unsupported RPC field '{struct_name}.{field.name}' "
                        f"of type '{field.cpp_type}'"
                    )
                count += used
        return count

    codec = rpc_scalar_codec(cpp_type)
    if codec is None:
        return None

    wire_type, push_fn, _ = codec
    value = expression
    if wire_type is not None:
        value = f"({wire_type})({expression})"
    lines.append(f"    {container}{access}{push_fn}({value});")
    return 1


def emit_rpc_get(lines, container: str, access: str, target: str,
                 cpp_type: str, wire_index: int, stack=()):
    """Rebuild a scalar or struct from sequential ArgList get calls."""
    fields = find_rpc_struct(cpp_type)
    if fields is not None:
        struct_name = normalize_rpc_cpp_type(cpp_type)
        if struct_name in stack:
            raise ValueError(f"Recursive RPC struct '{struct_name}'")

        for field in fields:
            for index in range(field.count):
                member = f"{target}.{field.name}"
                if field.count > 1:
                    member += f"[{index}]"
                wire_index = emit_rpc_get(
                    lines, container, access, member, field.cpp_type,
                    wire_index, stack + (struct_name,),
                )
        return wire_index

    codec = rpc_scalar_codec(cpp_type)
    if codec is None:
        raise ValueError(f"Unsupported RPC field type '{cpp_type}'")

    wire_type, _, get_fn = codec
    value = f"{container}{access}{get_fn}({wire_index})"
    target_type = normalize_rpc_cpp_type(cpp_type)
    if wire_type is not None and target_type != wire_type:
        cast_type = RPC_ENUMS.get(cpp_type.split("::")[-1], cpp_type)
        value = f"({cast_type})({value})"
    lines.append(f"    {target} = {value};")
    return wire_index + 1


def extract_arguments(function: RpcMethod, lines: List[str], get: bool = True, start_index: int = 0) -> List[str]:

    access = "->" if get else "."

    call_args = []
    wire_index = start_index
    for i, arg in enumerate(function.args):

        cpp_type = idl_to_cpp(arg.type_idl)
        is_struct = find_rpc_struct(cpp_type) is not None
        is_scalar = rpc_scalar_codec(cpp_type) is not None

        if is_struct or is_scalar:
            if get:
                lines.append(f"    {cpp_type} {arg.name}{{}};")
                wire_index = emit_rpc_get(
                    lines, "_args", "->", arg.name, cpp_type, wire_index
                )
            else:
                used = emit_rpc_push(
                    lines, "_args", ".", arg.name, cpp_type
                )
                if used is None:
                    raise ValueError(f"Unable to serialize RPC argument '{arg.name}'")
                wire_index += used

            call_args.append(arg.name)
            continue

        # Cant get the arg easily, fallback to blob
        fn_param = arg.name
        if get:
            blob_name = f"_{arg.name}_blob"
            lines.append(f"    const void* {blob_name} = _args->get_blob({wire_index}); // custom arg; fallback to blob")
            lines.append(f"    {cpp_type} {arg.name} = {default_cpp_value_expr(cpp_type)};")
            lines.append(f"    if ({blob_name} != nullptr) {arg.name} = *(({cpp_type} const*){blob_name});")
        else:
            lines.append(f"    _args.push_blob(&{fn_param}, sizeof({idl_to_cpp(arg.type_idl)})); // custom arg; fallback to blob")

        wire_index += 1
        call_args.append(arg.name)
    return call_args


# PARSERS
def parse_args(args_str: str) -> List[Argument]:
    """Parses 'type1 name1, type2 name2' into a list of Argument objects."""

    # No arguments
    args = []
    if not args_str or not args_str.strip():
        return args

    # Split by commas and parse each
    parts = [p.strip() for p in args_str.split(',') if p.strip()]
    for part in parts:

        # Direction modifiers are metadata; the C++ method still receives a ByteSpan.
        tokens = part.split()
        direction = "in"
        if tokens and tokens[0] == "inout":
            direction = tokens.pop(0)

        if len(tokens) >= 2:
            type_tok = " ".join(tokens[:-1])
            name_tok = tokens[-1]
            idl = cpp_type_to_idl(type_tok)
            args.append(Argument(type_idl=idl, name=name_tok, direction=direction))
        elif len(tokens) == 1:
            # only a type, create auto name
            type_tok = tokens[0]
            idl = cpp_type_to_idl(type_tok)
            args.append(Argument(type_idl=idl, name="arg0", direction=direction))
    return args

def parse_class_header(header_path: Path, class_name: str) -> Dict[str, Tuple[str, List[Tuple[str,str]]]]:
    """
    Read header and extract virtual function declarations for class_name.
    Returns a dict: function_name -> (return_type_cpp, [(param_type, param_name), ...])
    """

    # Try open the header
    out = {}
    try:
        text = header_path.read_text()
    except Exception as e:
        raise ValueError(f"Could not read header file {header_path}: {e}")

    # Try to get the lines inside the class
    class_re = re.compile(r'\bclass\s+' + re.escape(class_name) + r'\b([^;{]*)\{', re.MULTILINE)
    class_lines = class_re.search(text)
    if not class_lines:
        raise ValueError(f"Could not find class {class_name} in {header_path}")

    # Find the end of the class block
    start = class_lines.start()
    brace_level = 0
    end = None
    for i in range(start, len(text)):
        if text[i] == '{':
            brace_level += 1
            if brace_level == 1:
                block_start = i+1
        elif text[i] == '}':
            brace_level -= 1
            if brace_level == 0:
                end = i
                break
    if end is None:
        raise ValueError(f"Could not find end of class {class_name} in {header_path}")
    class_block = text[block_start:end]

    # Find all the virtual functions (including =0, const, override)
    function_re = re.compile(r'virtual\s+([^\(\);]+?)\s+(\w+)\s*\(([^\)]*)\)\s*(?:const\s*)?(?:=\s*0\s*)?(?:override\s*)?;', re.MULTILINE)
    for function_line in function_re.finditer(class_block):

        # Split the structure
        return_type     = function_line.group(1).strip()
        name            = function_line.group(2).strip()
        params          = function_line.group(3).strip()

        # No params
        if not params:
            out[name] = (return_type, [])
            continue

        # Parse each param
        param_list = []
        for part in [p.strip() for p in params.split(',') if p.strip()]:

            # Extract type and name
            tokens = part.split()
            if len(tokens) >= 2:
                p_type = " ".join(tokens[:-1])
                p_name = tokens[-1]
            else:
                p_type = tokens[0]
                p_name = "arg0"

            # Normalise type: remove 'const' but keep pointer '*' attached
            p_type = re.sub(r'\bconst\b', '', p_type).strip()
            p_type = normalize_pointer_spacing(p_type)
            param_list.append((p_type, p_name))

        out[name] = (return_type, param_list)
    return out

def parse_rpc_file(file_path: Path) -> RpcService:
    content = file_path.read_text()
    functions = []
    events = []

    # Get the metadata
    package = re.search(r'^\s*package\s+([\w\.]+);?', content, re.MULTILINE)
    version = re.search(r'^\s*version\s+([\d\.]+);?', content, re.MULTILINE)
    output_path = re.search(r'^\s*path\s+([\S]+);?', content, re.MULTILINE)

    # Clean the metadata
    path_raw = output_path.group(1) if output_path else "/"
    clean_path = path_raw.strip('/').replace('\r', '').replace('\n', '')

    # Class servers can have a header and namespace
    class_header_match = re.search(r'^\s*class\s*<([^>]+)>', content, re.MULTILINE)
    class_header = class_header_match.group(1).strip() if class_header_match else None
    namespace = re.search(r'^\s*namespace\s+([\w:]+);?', content, re.MULTILINE)
    include_matches = re.findall(r'^\s*include\s+(<[^>]+>|"[^"]+")\s*;?\s*$', content, re.MULTILINE)

    # Check for a class service: "service class ClassName service_pattern { ... }"
    service_re = re.compile(r'^\s*service\s+class\s+(\w+)\s+([\w\{\}_]+)\s*\{(.*?)\}', re.MULTILINE | re.DOTALL)
    service_class = service_re.search(content)
    if  service_class:
        class_name      = service_class.group(1)
        service_pattern = service_class.group(2)
        body            = service_class.group(3)
    else:

        # Check for a simple service: "service service_pattern { ... }"
        srv_simple = re.search(r'^\s*service\s+(\w+)\s*\{(.*?)\}', content, re.MULTILINE | re.DOTALL)
        if srv_simple:
            class_name      = None
            service_pattern = srv_simple.group(1)
            body            = srv_simple.group(2)
        else:
            raise ValueError("No valid service definition found in RPC file.")


    # RPC functions can either be provided or fetched from the class
    rpc_pattern_full = re.compile(r'^\s*rpc\s+(?:\[(.*?)\]\s*)?(?:\(([^)]*)\)|([^\s(]+))\s+(\w+)\s*\(([^)]*)\)\s*(?:\[(.*?)\]\s*)?;?\s*$',re.MULTILINE,)
    rpc_pattern_auto = re.compile(r'^\s*rpc\s+(\w+)\s*;\s*$', re.MULTILINE)

    # Fine all full definitions
    for match in rpc_pattern_full.finditer(body):

        # Extract the flags, return types, name, and args
        flags_prefix_str, multiret_str, singleret_str, function_name, args_str, flags_suffix_str = match.groups()

        # Parse the extracted data
        flags = []
        if flags_prefix_str:
            flags.extend([f.strip() for f in flags_prefix_str.split(',') if f.strip()])
        if flags_suffix_str:
            flags.extend([f.strip() for f in flags_suffix_str.split(',') if f.strip()])
        # Keep first occurrence order while removing duplicates when both forms are used.
        flags = list(dict.fromkeys(flags))
        arguments = parse_args(args_str)

        # Get the return types of the function
        if multiret_str:
            return_types = [t.strip() for t in multiret_str.split(',') if t.strip()]
        else:
            return_types = [singleret_str.strip()] if singleret_str else ["void"]

        functions.append(RpcMethod(name=function_name, args=arguments, return_types=return_types, flags=flags))

    # Find all auto definitions that weren't already defined (will be filled from class header later)
    for match in rpc_pattern_auto.finditer(body):
        function_name = match.group(1)
        if any(f.name == function_name for f in functions):
            continue
        functions.append(RpcMethod(name=function_name, args=[], return_types=["void"], flags=[]))

    # Find all event definitions
    event_pattern = re.compile(r'^\s*event\s+(\w+)\s*\(([^)]*)\)\s*;\s*$', re.MULTILINE)
    for match in event_pattern.finditer(body):
        name = match.group(1)
        args_str = match.group(2)
        arguments = parse_args(args_str)
        events.append(Event(name=name, args=arguments))

    return RpcService(
        name=class_name if class_name else service_pattern,
        package=package.group(1) if package else "",
        version=version.group(1) if version else "",
        path_raw=path_raw,
        clean_path=clean_path,
        functions=functions,
        events=events,
        source_file=file_path,
        class_header=class_header,
        class_name=class_name,
        service_pattern=service_pattern,
        namespace=namespace.group(1) if namespace else "",
        extra_includes=include_matches
    )

# GENERATORS

def generate_service_class_files(service: RpcService, output_inc: Path, output_src: Path):
    """
    Generates:
      - <ClassName>_server.h,cpp
      - <ClassName>_client.h,cpp

    Reading signatures from service.class_header if present.
    """
    class_name = service.class_name
    header_file = service.class_header
    if not class_name:
        raise ValueError("Service class generation requested but no class name specified.")

    lib_name = service.source_file.parent.name
    header_path = service.source_file.parent / "include" / lib_name / header_file
    if header_file:
        if not header_path.exists():
            raise ValueError(f"Header file '{header_file}' not found for service class '{class_name}' at '{header_path}'.")

    # Parse the header to get the function signatures
    parsed_functions = {}
    if header_path:
        parsed_functions = parse_class_header(header_path, class_name)

    # Update all the functions in the rpc with the correct signatures
    for function in service.functions:

        # Function not parsed from header, skip
        if function.name not in parsed_functions:
            continue

        ret_type_cpp, params = parsed_functions[function.name]

        # Convert the c++ types into idl types
        declared_args = {arg.name: arg for arg in function.args}
        args = []
        for (ptype, pname) in params:
            declared = declared_args.get(pname)
            direction = declared.direction if declared else "in"
            args.append(Argument(
                type_idl=cpp_type_to_idl(ptype),
                name=pname,
                direction=direction,
            ))

        # Save the C++ signature while retaining IDL direction annotations.
        function.args = args
        function.return_types = [sanitize_cpp_type(ret_type_cpp)]

        # This implementation currently supports inout byte spans on void RPCs.
        for arg in function.args:
            if arg.direction == "inout":
                if cpp_type_to_idl(arg.type_cpp) != "bytes":
                    raise ValueError(
                        f"inout is currently supported only for bytes: {function.name}.{arg.name}"
                    )
                if function.cpp_return_type != "void":
                    raise ValueError(
                        f"inout is currently supported only on void RPCs: {function.name}"
                    )

    # Files to be generated
    class_lower = class_name.lower()
    srv_h = output_inc / f"{class_lower}_server.h"
    cli_h = output_inc / f"{class_lower}_client.h"
    srv_cpp = output_src / f"{class_lower}_server.cpp"
    cli_cpp = output_src / f"{class_lower}_client.cpp"

    # File data
    srv_h_lines = []
    cli_h_lines = []
    srv_cpp_lines = []
    cli_cpp_lines = []

    # Make the output directories
    output_inc.mkdir(parents=True, exist_ok=True)
    output_src.mkdir(parents=True, exist_ok=True)

    # Function so that collapsable in editor
    def generate_service_class_headers():

        # Shared lines
        both = [srv_h_lines, cli_h_lines]

        # Header guards
        srv_gaurd = "{0}_{1}_SERVER_H".format(
            service.namespace.upper().replace("::", "_"),
            class_name.upper()
        )

        client_gaurd = "{0}_{1}_CLIENT_H".format(
            service.namespace.upper().replace("::", "_"),
            class_name.upper()
        )

        start_header(srv_h_lines, srv_gaurd)
        start_header(cli_h_lines, client_gaurd)

        # Setup includes
        lib_name = service.source_file.parent.name
        add_lines("#include <libkpi/ipc/rpc.h>", both)
        add_lines("#include <libcommon/string.h>", both)

        if service_uses_bytes(service):
            add_lines("#include <libcommon/byte_span.h>", both)

        if header_file:
            add_lines(f"#include <{lib_name}/{header_file}>", both)

        add_extra_includes(srv_h_lines, service.extra_includes)
        add_extra_includes(cli_h_lines, service.extra_includes)

        if service.events:
            srv_h_lines.extend([
                "#include <libcommon/map.h>",
                "#include <libcommon/vector.h>",
            ])

        add_lines("", both)

        # Namespace
        add_lines("using mstring = MaxOS::string;", both)
        add_lines("", both)

        if service.namespace:
            add_lines(f"namespace {service.namespace} {{", both)

        add_lines("", both)

        # Server class
        srv_h_lines.extend([
            f"class {class_name}Server {{",
            "private:",
            f"    static {class_name}Server* s_instance;",
            f"    {class_name}* m_driver;",
            "    uint64_t m_endpoint = 0;",
        ])

        if service.events:
            srv_h_lines.append(
                "    MaxOS::common::Map<mstring, MaxOS::common::Vector<mstring>> m_event_subscribers;"
            )

        srv_h_lines.extend([
            "",
            "public:",
            f"    {class_name}Server({class_name}* driver);",
            f"    ~{class_name}Server();",
            "",
            f"    static {class_name}Server* server();",
            f"    static {class_name}* driver();",
            "",
            "    void start(mstring id);",
            "    uint64_t open(mstring id);",
            "    bool process_next();",
        ])

        if service.events:

            srv_h_lines.extend([
                "",
                "    void subscribe_event(const mstring& event, const mstring& endpoint);",
                "    void unsubscribe_event(const mstring& event, const mstring& endpoint);",
            ])

            for event in service.events:
                args = arg_decl_list(event.args)
                srv_h_lines.append(
                    f"    void fire_{event.name}({args});"
                )

        srv_h_lines.append("};")
        add_lines("", both)

        # Client class
        cli_h_lines.extend([
            f"class {class_name}Client : public {class_name} {{",
            "private:",
            "    mstring m_id;",
            "",
            "public:",
            f"    explicit {class_name}Client(mstring id);",
            f"    ~{class_name}Client();",
            ""
        ])

        for function in service.functions:

            ret = function.cpp_return_type
            args = arg_decl_list(function.args)

            cli_h_lines.append(
                f"    virtual {ret} {function.name}({args.strip()});"
            )

        cli_h_lines.append("};")

        # Event handler interface
        if service.events:

            cli_h_lines.extend([
                "",
                f"class EventHandler_{class_name} {{",
                "private:",
                "    uint64_t m_endpoint = 0;",
                "    mstring m_server_name;",
                "    mstring m_client_endpoint;",
                "",
                "public:",
                f"    explicit EventHandler_{class_name}(mstring id);",
                f"    virtual ~EventHandler_{class_name}();",
                ""
            ])

            for event in service.events:

                args = arg_decl_list(event.args)

                cli_h_lines.append(
                    f"    virtual void {event.name}({args}) = 0;"
                )

            cli_h_lines.extend([
                "",
                "    bool try_setup_self();",
                "    bool process_next();",
                "};",
            ])

        # Close namespace
        if service.namespace:
            add_lines("} // namespace " + service.namespace, both)

        end_header(srv_h_lines, srv_gaurd)
        end_header(cli_h_lines, client_gaurd)
    generate_service_class_headers()

    # Function so that collapsable in editor TODO: move to separate functions like service class headers
    def generate_service_class_files():

        # Shared lines
        both = [srv_cpp_lines, cli_cpp_lines]

        # Path to the headers
        lib_name = service.source_file.parent.name
        path = f"{lib_name}/{service.clean_path}/" if service.clean_path else ""

        # Setup header stuff
        srv_cpp_lines.append(f'#include <{path}{srv_h.name}>')
        cli_cpp_lines.append(f'#include <{path}{cli_h.name}>')

        if service.events:
            cli_cpp_lines.append("#include <libcommon/map.h>")

        add_lines("", both)
        add_lines("using namespace MaxOS::KPI::ipc;", both)

        # Namespace
        if service.namespace != "":
            add_lines(f"namespace {service.namespace} {{", both)
            add_lines("", both)

        # Server: static instance
        srv_cpp_lines.append(f"{class_name}Server* {class_name}Server::s_instance = nullptr;")
        srv_cpp_lines.append("")

        # Server: forward declare wrappers
        for function in service.functions:
            srv_cpp_lines.append(
                f"static void {function.name}_wrapper(ArgList* args, ArgList* returns);"
            )

        if service.events:
            srv_cpp_lines.extend([
                f"static void _subscribe_{class_lower}_events_wrapper(ArgList* args, ArgList* returns);",
                f"static void _unsubscribe_{class_lower}_events_wrapper(ArgList* args, ArgList* returns);",
            ])

        srv_cpp_lines.append("")

        # Server: Class
        srv_cpp_lines.extend([
            f"{class_name}Server::{class_name}Server({class_name}* driver) {{",
            "",
            "      // Setup references",
            "      s_instance = this;",
            "      m_driver = driver;",
            "",
            "      // Register RPC calls",
        ])

        for function in service.functions:
            srv_cpp_lines.append(f'      register_function("{function.name}", {function.name}_wrapper);')

        if service.events:
            srv_cpp_lines.extend([
                f'      register_function("_subscribe_{class_lower}_events", _subscribe_{class_lower}_events_wrapper);',
                f'      register_function("_unsubscribe_{class_lower}_events", _unsubscribe_{class_lower}_events_wrapper);',
            ])

        srv_cpp_lines.extend([
            "}",
            "",
            f"{class_name}Server::~{class_name}Server() = default;",
            "",
            f"{class_name}Server* {class_name}Server::server() {{",
            "    if (s_instance == nullptr)",
            "        return nullptr;",
            "",
            "    return s_instance;",
            "}",
            "",
            f"{class_name}* {class_name}Server::driver() {{",
            "    if (s_instance == nullptr)",
            "        return nullptr;",
            "",
            "    return s_instance->m_driver;",
            "}",
            "",
            f"uint64_t {class_name}Server::open(mstring id) {{",
            '    mstring server_name = (mstring)"driver_" + id;',
            "    m_endpoint = create_endpoint(server_name.c_str());",
            "    return m_endpoint;",
            "}",
            "",
            f"bool {class_name}Server::process_next() {{",
            "    return m_endpoint != 0 && rpc_server_process_next(m_endpoint, false);",
            "}",
            "",
            f"void {class_name}Server::start(mstring id) {{",
            "    if (open(id) == 0)",
            "        return;",
            "    rpc_server_loop(m_endpoint);",
            "}",
            "",


        ])

        # Server-side events
        if service.events:

            # Subscribe
            srv_cpp_lines.extend([
                f"void {class_name}Server::subscribe_event(const mstring& event, const mstring& endpoint) {{",
                "    m_event_subscribers[event].push_back(endpoint);",
                "}",
                "",
                f"void {class_name}Server::unsubscribe_event(const mstring& event, const mstring& endpoint) {{",
                "    auto it = m_event_subscribers.find(event);",
                "    if (it != m_event_subscribers.end())",
                "        it->second.erase(endpoint);",
                "}",
                "",
            ])

            # Subscribe RPC wrapper
            srv_cpp_lines.extend([
                f"static void _subscribe_{class_lower}_events_wrapper(ArgList* _args, ArgList*) {{",
                f"    auto* server = {class_name}Server::server();",
                "    if (!server) return;",
                "",
                "    mstring endpoint = _args->get_string(0);",
                "",
                "    for (size_t i = 1; i < _args->arg_count(); ++i)",
                "        server->subscribe_event(_args->get_string(i), endpoint);",
                "}",
                "",
            ])

            # Unsubscribe RPC wrapper
            srv_cpp_lines.extend([
                f"static void _unsubscribe_{class_lower}_events_wrapper(ArgList* _args, ArgList*) {{",
                f"    auto* server = {class_name}Server::server();",
                "    if (!server) return;",
                "",
                "    mstring endpoint = _args->get_string(0);",
                "",
                "    for (size_t i = 1; i < _args->arg_count(); ++i)",
                "        server->unsubscribe_event(_args->get_string(i), endpoint);",
                "}",
                "",
            ])

            # Event publishers
            for event in service.events:

                args = arg_decl_list(event.args)
                rpc_name = f"{class_lower}_{event.name}"

                srv_cpp_lines.extend([
                    f"void {class_name}Server::fire_{event.name}({args}) {{",
                    f'    auto it = m_event_subscribers.find("{event.name}");',
                    "    if (it == m_event_subscribers.end()) return;",
                    "",
                    "    for (auto& endpoint : it->second) {",
                    "        ArgList _args;",
                    "        _args.push_string(endpoint);",
                    ""
                ])

                extract_arguments(event, srv_cpp_lines, get=False)

                srv_cpp_lines.extend([
                    "",
                    f'        rpc_call(endpoint.c_str(), "{rpc_name}", &_args, nullptr, (size_t)RPCMEssageFlags::ONE_WAY);',
                    "    }",
                    "}",
                    ""
                ])

        # Server: wrappers
        for function in service.functions:

            # Define the function
            srv_cpp_lines.append(f"static void {function.name}_wrapper(ArgList* _args, ArgList* _returns) {{")
            srv_cpp_lines.append(f"")
            srv_cpp_lines.append(f"     // Get the driver")
            srv_cpp_lines.append(f"     {class_name}* driver = {class_name}Server::driver();")
            srv_cpp_lines.append(f"     if (driver == nullptr) return;")
            srv_cpp_lines.append(f"")

            # Extract the args from the args list
            call_args = extract_arguments(function, srv_cpp_lines, get=True)
            srv_cpp_lines.append("")

            # Void function
            if function.cpp_return_type == "void" or (len(function.return_types) == 1 and function.return_types[0].lower() == "void"):
                srv_cpp_lines.append(f"     driver->{function.name}({', '.join(call_args)});")
                for arg in function.args:
                    if arg.direction == "inout":
                        srv_cpp_lines.append(f"     _returns->push_bytes({arg.name});")
                srv_cpp_lines.append("}")
                srv_cpp_lines.append("")
                continue

            # Get the return value
            return_value = function.cpp_return_type

            # Call the function and push the return value
            srv_cpp_lines.append(f"    {return_value} _ret = driver->{function.name}({', '.join(call_args)});")
            push_fn = PUSH_FUNC_MAP.get(cpp_type_to_idl(return_value))
            if push_fn:
                srv_cpp_lines.append(f"    _returns->{push_fn}(_ret);")
            elif find_rpc_struct(return_value) is not None:
                emit_rpc_push(
                    srv_cpp_lines, "_returns", "->", "_ret", return_value
                )
            else:
                srv_cpp_lines.append(f"    _returns->push_blob(&_ret, sizeof({return_value}));")
            srv_cpp_lines.append("}")
            srv_cpp_lines.append("")

        # Client: class (TODO: build constructor with pattern
        cli_cpp_lines.append(f"{class_name}Client::{class_name}Client(mstring id) {{")
        cli_cpp_lines.append(f'   m_id = (mstring)"driver_" + id;')
        cli_cpp_lines.append(f'   rpc_wait_for_server(m_id.c_str());')
        cli_cpp_lines.append("}")
        cli_cpp_lines.append("")
        cli_cpp_lines.append(f"{class_name}Client::~{class_name}Client() = default;")
        cli_cpp_lines.append("")

        # Client: functions
        for function in service.functions:

            # Get return type and args
            ret = function.cpp_return_type
            args_decl = arg_decl_list(function.args)

            # Define the function
            cli_cpp_lines.append(f"{ret} {class_name}Client::{function.name}({args_decl.strip()}) " + "{")
            cli_cpp_lines.append("    ArgList _args;")
            cli_cpp_lines.append("    ArgList _returns;")
            cli_cpp_lines.append("")

            #  Call the RPC
            call_args = extract_arguments(function, cli_cpp_lines, get=False)
            if len(call_args): cli_cpp_lines.append("")
            cli_cpp_lines.append(f'    rpc_call(m_id.c_str(), "{function.name}", &_args, &_returns, 0);')

            inout_args = [arg for arg in function.args if arg.direction == "inout"]
            for index, arg in enumerate(inout_args):
                returned = f"rpc_out_{arg.name}_{index}"
                copy_size = f"rpc_copy_size_{index}"
                copy_index = f"rpc_copy_index_{index}"
                cli_cpp_lines.extend([
                    f"    auto {returned} = _returns.get_bytes({index});",
                    f"    if ({returned}.data != nullptr && {arg.name}.data != nullptr) {{",
                    f"        size_t {copy_size} = {returned}.size < {arg.name}.size ? {returned}.size : {arg.name}.size;",
                    f"        for (size_t {copy_index} = 0; {copy_index} < {copy_size}; ++{copy_index})",
                    f"            {arg.name}.data[{copy_index}] = {returned}.data[{copy_index}];",
                    "    }",
                ])

            # No return
            if function.cpp_return_type == "void" or (len(function.return_types) == 1 and function.return_types[0].lower() == "void"):
                cli_cpp_lines.append("    return;")
                cli_cpp_lines.append("}")
                cli_cpp_lines.append("")
                continue

            # Get the return value
            return_value = function.cpp_return_type
            get_fn = GET_FUNC_MAP.get(cpp_type_to_idl(return_value))
            if get_fn:
                cli_cpp_lines.append(f"    return _returns.{get_fn}(0);")
            elif find_rpc_struct(return_value) is not None:
                cli_cpp_lines.append(f"    {return_value} _ret{{}};")
                emit_rpc_get(
                    cli_cpp_lines, "_returns", ".", "_ret", return_value, 0
                )
                cli_cpp_lines.append("    return _ret;")
            else:
                cli_cpp_lines.append("    const void* _ret_blob = _returns.get_blob(0);")
                cli_cpp_lines.append(f"    if (_ret_blob != nullptr) return *(({return_value} const*)_ret_blob);")
                cli_cpp_lines.append(f"    return {default_cpp_value_expr(return_value)};")
            cli_cpp_lines.append("}")
            cli_cpp_lines.append("")

        # Client-side event support
        if service.events:

            handlers_name = f"g_{class_lower}_event_handlers"
            registered_name = f"g_{class_lower}_event_functions_registered"
            counter_name = f"g_{class_lower}_next_event_id"

            # Global event handler registry
            cli_cpp_lines.extend([
                "",
                f"static MaxOS::common::Map<mstring, EventHandler_{class_name}*>* {handlers_name} = nullptr;",
                f"static bool {registered_name} = false;",
                f"static uint64_t {counter_name} = 0;",
                ""
            ])

            # Generate event RPC wrappers
            for event in service.events:

                wrapper_name = f"_{class_lower}_{event.name}_event_wrapper"
                rpc_name = f"{class_lower}_{event.name}"

                cli_cpp_lines.extend([
                    f"static void {wrapper_name}(ArgList* _args, ArgList*) {{",
                    "",
                    "    // Identify which event listener received this message",
                    "    mstring _rpc_listener_endpoint = _args->get_string(0);",
                    "",
                    f"    if (!{handlers_name}) return;",
                    "",
                    f"    auto it = {handlers_name}->find(_rpc_listener_endpoint);",
                    f"    if (it == {handlers_name}->end() || !it->second) return;",
                    "",
                    f"    EventHandler_{class_name}* _rpc_handler = it->second;",
                    ""
                ])

                call_args = extract_arguments(
                    event,
                    cli_cpp_lines,
                    get=True,
                    start_index=1
                )

                cli_cpp_lines.extend([
                    "",
                    f"    _rpc_handler->{event.name}({', '.join(call_args)});",
                    "}",
                    ""
                ])

            # Constructor
            cli_cpp_lines.extend([
                f"EventHandler_{class_name}::EventHandler_{class_name}(mstring id) {{",
                '    m_server_name = (mstring)"driver_" + id;',
                f'    m_client_endpoint = (mstring)"{class_lower}_events_" + mstring(MaxOS::KPI::processes::pid()) + "_" + id + "_" + mstring({counter_name}++);',
                "}",
                ""
            ])

            # Destructor
            cli_cpp_lines.extend([
                f"EventHandler_{class_name}::~EventHandler_{class_name}() {{",
                "",
                "    if (!m_endpoint)",
                "        return;",
                "",
                f"    if ({handlers_name})",
                f"        {handlers_name}->erase(m_client_endpoint);",
                "",
                "    // Unsubscribe from events",
                "    ArgList _args;",
                "    _args.push_string(m_client_endpoint);",
            ])

            for event in service.events:
                cli_cpp_lines.append(f'    _args.push_string("{event.name}");')

            cli_cpp_lines.extend([
                "",
                f'    rpc_call(m_server_name.c_str(), "_unsubscribe_{class_lower}_events", &_args, nullptr, (size_t)RPCMEssageFlags::ONE_WAY);',
                "",
                "    close_endpoint(m_endpoint);",
                "    m_endpoint = 0;",
                "}",
                ""
            ])

            # Try setup
            cli_cpp_lines.extend([
                f"bool EventHandler_{class_name}::try_setup_self() {{",
                "",
                "    // Already connected",
                "    if (m_endpoint)",
                "        return true;",
                "",
                "    // Check that the driver server is available",
                "    uint64_t server_endpoint = open_endpoint(m_server_name.c_str());",
                "    if (!server_endpoint)",
                "        return false;",
                "",
                "    close_endpoint(server_endpoint);",
                "",
                "    // Initialise the event registry",
                f"    if (!{handlers_name})",
                f"        {handlers_name} = new MaxOS::common::Map<mstring, EventHandler_{class_name}*>();",
                "",
                "    // Register RPC wrappers once per process",
                f"    if (!{registered_name}) {{",
            ])

            for event in service.events:
                wrapper_name = f"_{class_lower}_{event.name}_event_wrapper"
                rpc_name = f"{class_lower}_{event.name}"

                cli_cpp_lines.append(
                    f'        register_function("{rpc_name}", {wrapper_name});'
                )

            cli_cpp_lines.extend([
                f"        {registered_name} = true;",
                "    }",
                "",
                "    // Create the receiving endpoint before subscribing",
                "    m_endpoint = create_endpoint(m_client_endpoint.c_str());",
                "    if (!m_endpoint)",
                "        return false;",
                "",
                "    // Register this particular handler instance",
                f"    {handlers_name}->insert(m_client_endpoint, this);",
                "",
                "    // Subscribe to events",
                "    ArgList _args;",
                "    _args.push_string(m_client_endpoint);",
            ])

            for event in service.events:
                cli_cpp_lines.append(
                    f'    _args.push_string("{event.name}");'
                )

            cli_cpp_lines.extend([
                "",
                f'    if (!rpc_call(m_server_name.c_str(), "_subscribe_{class_lower}_events", &_args, nullptr, (size_t)RPCMEssageFlags::ONE_WAY)) {{',
                f"        {handlers_name}->erase(m_client_endpoint);",
                "        close_endpoint(m_endpoint);",
                "        m_endpoint = 0;",
                "        return false;",
                "    }",
                "",
                "    return true;",
                "}",
                ""
            ])

            # Process pending events
            cli_cpp_lines.extend([
                f"bool EventHandler_{class_name}::process_next() {{",
                "    return m_endpoint && rpc_server_process_next(m_endpoint, false);",
                "}",
                ""
            ])

        # Close namespace
        if service.namespace != "":
            add_lines("} // namespace " + service.namespace, both)

    generate_service_class_files()

    # Write the files
    srv_h.write_text("\n".join(srv_h_lines))
    cli_h.write_text("\n".join(cli_h_lines))
    srv_cpp.write_text("\n".join(srv_cpp_lines))
    cli_cpp.write_text("\n".join(cli_cpp_lines))

    log(f"Generated service-class files for {class_name}")

def generate_types_header(service: RpcService, output_path: Path):

    lines = []

    # Header start
    header = f"{service.name.upper()}_TYPES_H"
    start_header(lines, header)

    # Includes
    lines.extend([
        "#include <cstdint>",
        "#include <libkpi/ipc/rpc.h>",
        "using mstring = MaxOS::string;",
        ""
    ])
    add_extra_includes(lines, service.extra_includes)
    if service.extra_includes:
        lines.append("")

    # Multi-return structs
    for function in service.functions:

        # Skip normal returns
        if not function.is_multireturn:
            continue

        # Create the struct
        lines.append(f"struct {function.name}_result_t {{")
        for i, r_type in enumerate(function.return_types):
            lines.append(f"    {idl_to_cpp(r_type)} v{i};")
        lines.append("};")

        lines.append("")

    # Save the file
    end_header(lines, header)
    output_path.write_text("\n".join(lines))

def generate_server_header(service: RpcService, output_path: Path, include_prefix: str):

    lines = []

    # Header guard
    header_guard = f"{service.name.upper()}_SERVER_H"
    start_header(lines, header_guard)

    # Includes and consistent function
    lines.extend([
        "#include <libkpi/ipc/rpc.h>",
        f"#include <{include_prefix}{service.name}_types.h>",
    ])
    add_extra_includes(lines, service.extra_includes)
    lines.extend([
        "using mstring = MaxOS::string;",
        "",
        f"uint64_t register_{service.name}();",
        f"void run_{service.name}();",
        ""
    ])

    # Declare functions
    for function in service.functions:
        arg_str = ", ".join([f"{arg.type_cpp} {arg.name}" for arg in function.args])
        lines.append(f"{function.cpp_return_type} {function.name}({arg_str});")

    # Declare fire funtions
    lines.append("")
    for event in service.events:
        cpp_arg_list = ", ".join(f"{arg.type_cpp} {arg.name}" for arg in event.args)
        lines.append(f"void fire_{event.name}({cpp_arg_list});")

    # Save the file
    end_header(lines, header_guard)
    output_path.write_text("\n".join(lines))

def generate_client_header(service: RpcService, output_path: Path, include_prefix: str):

    lines = []

    # Header guard
    header_guard = f"{service.name.upper()}_CLIENT_H"
    start_header(lines, header_guard)

    # Includes and consistent function
    lines.extend([
        "#include <libkpi/ipc/rpc.h>",
        f"#include <{include_prefix}{service.name}_types.h>",
    ])
    add_extra_includes(lines, service.extra_includes)
    lines.extend([
        "",
        "using namespace MaxOS::KPI::ipc;",
        "using mstring = MaxOS::string;",
        "",
        f"void wait_for_{service.name}_server();",
        f"mstring get_{service.name}_endpoint_name();",
        ""
    ])

    # Declare functions
    for function in service.functions:
        arg_str = ", ".join([f"{arg.type_cpp} {arg.name}" for arg in function.args])
        lines.append(f"{function.cpp_return_type} {function.name}({arg_str});")

    # Generate event handler
    lines.append("")
    if service.events:
        lines.append(f"class EventHandler_{service.name} {{")
        lines.append( "    private:")
        lines.append( "        uint64_t m_endpoint = 0;")
        lines.append( "")
        lines.append( "    public:")
        lines.append(f"        virtual ~EventHandler_{service.name}() = default;")
        for event in service.events:
            cpp_arg_list = ", ".join(f"{arg.type_cpp} {arg.name}" for arg in event.args)
            lines.append(f"        virtual void {event.name}({cpp_arg_list}) = 0;")
        lines.append( "        bool try_setup_self();")
        lines.append( "        bool process_next();")
        lines.append("};")
        lines.append("")
        lines.append(f"uint64_t register_{service.name}_event_listener(EventHandler_{service.name}* handler);")
        lines.append(f"void run_{service.name}_event_listener(EventHandler_{service.name}* handler);")
        lines.append("")

    # Save the file
    end_header(lines, header_guard)
    output_path.write_text("\n".join(lines))

def generate_server_source(service: RpcService, output_path: Path, include_prefix: str):

    # Includes
    lines = [
        f"#include <{include_prefix}{service.name}_server.h>",
    ]
    add_extra_includes(lines, service.extra_includes)
    lines.extend([
        "",
        "using namespace MaxOS::KPI::ipc;",
        ""
    ])

    # Wrappers TODO: make into reusable function for both
    for function in service.functions:

        # Define the function
        lines.append(f"static void {function.name}_wrapper(ArgList* _args, ArgList* _returns) {{")

        # Unpack arguments
        call_args = extract_arguments(function, lines, get=True)

        # Call implementation
        call_str = f"{function.name}({', '.join(call_args)})"
        if function.is_multireturn:
            lines.append(f"    {function.cpp_return_type} _ret = {call_str};")
            for i, r_type in enumerate(function.return_types):
                push_fn = PUSH_FUNC_MAP.get(r_type)
                if push_fn:
                    lines.append(f"    _returns->{push_fn}(_ret.v{i});")
                elif find_rpc_struct(r_type) is not None:
                    emit_rpc_push(lines, "_returns", "->", f"_ret.v{i}", r_type)
                else:
                    lines.append(f"    _returns->push_blob(&_ret.v{i}, sizeof({idl_to_cpp(r_type)}));")
        elif function.cpp_return_type == "void":
            lines.append(f"    {call_str};")
        else:
            lines.append(f"    {function.cpp_return_type} _ret = {call_str};")
            push_fn = PUSH_FUNC_MAP.get(function.return_types[0])
            if push_fn:
                lines.append(f"    _returns->{push_fn}(_ret);")
            elif find_rpc_struct(function.return_types[0]) is not None:
                emit_rpc_push(
                    lines, "_returns", "->", "_ret", function.return_types[0]
                )
            else:
                lines.append(f"    _returns->push_blob(&_ret, sizeof({function.cpp_return_type}));")
        lines.append("}")
        lines.append("")

    # Event Handlers
    lines.append("// Event subscription")
    lines.append("static MaxOS::common::Map<mstring, MaxOS::common::Vector<mstring> >* g_event_subscribers = nullptr;")
    lines.append("")
    lines.append("static void _subscribe_events_wrapper(ArgList* _args, ArgList* _returns) {")
    lines.append("    mstring client_ep = _args->get_string(0);")
    lines.append("    while (_args->has_more()) {")
    lines.append('        mstring event = _args->get_string();')
    lines.append("        (*g_event_subscribers)[event].push_back(client_ep);")
    lines.append("    }")
    lines.append("}")
    lines.append("")
    lines.append("static void _unsubscribe_events_wrapper(ArgList* _args, ArgList* _returns) {")
    lines.append("    mstring client_ep = _args->get_string(0);")
    lines.append("    while (_args->has_more()) {")
    lines.append('        mstring event = _args->get_string();')
    lines.append("        (*g_event_subscribers)[event].erase(client_ep);")
    lines.append("    }")
    lines.append("}")
    lines.append("")

    # Server registerer
    lines.append(f"uint64_t register_{service.name}() {{")
    for function in service.functions:
        lines.append(f'    register_function("{function.name}", {function.name}_wrapper);')
    lines.append('    register_function("_subscribe_events", _subscribe_events_wrapper);')
    lines.append('    register_function("_unsubscribe_events", _unsubscribe_events_wrapper);')
    lines.append("")
    lines.append("    g_event_subscribers = new MaxOS::common::Map<mstring, MaxOS::common::Vector<mstring>>();")
    for event in service.events:
        lines.append(f"    g_event_subscribers -> insert(\"{event.name}\", {"{}"});")
    lines.append("")
    lines.append(f'    return create_endpoint("{service.name}");')
    lines.append("}")
    lines.append("")

    # Fire Event
    for event in service.events:
        cpp_arg_list = ", ".join(f"{arg.type_cpp} {arg.name}" for arg in event.args)
        lines.append(f"void fire_{event.name}({cpp_arg_list}) {{")
        lines.append(f'    for (auto& ep : (*g_event_subscribers)["{event.name}"]) {{')
        lines.append( "        ArgList _args;")
        for arg in event.args:
            cpp_type = idl_to_cpp(arg.type_idl)
            if find_rpc_struct(cpp_type) is not None or rpc_scalar_codec(cpp_type) is not None:
                emit_rpc_push(lines, "_args", ".", arg.name, cpp_type)
            else:
                push_fn = arg.push_func if arg.push_func else "push_blob"
                if push_fn:
                    lines.append(f"        _args.{push_fn}({arg.name});")
                else:
                    lines.append(f"        _args.push_blob(&{arg.name}, sizeof({arg.type_cpp}));")
        lines.append(f'        rpc_call(ep.c_str(), "{event.name}", &_args, nullptr, (size_t)RPCMEssageFlags::ONE_WAY);')
        lines.append( "    }")
        lines.append( "}")
        lines.append( "")

    # Server loop
    lines.append(f"void run_{service.name}() {{")
    lines.append(f'    rpc_server_loop(register_{service.name}());')
    lines.append("}")


    # Save the file
    output_path.write_text("\n".join(lines))

def generate_client_source(service: RpcService, output_path: Path, include_prefix: str):

    # Includes and consistent functions
    lines = [
        f"#include <{include_prefix}{service.name}_client.h>",
    ]
    add_extra_includes(lines, service.extra_includes)
    lines.extend([
        "",
        "using namespace MaxOS::KPI::ipc;",
        "",
        f"void wait_for_{service.name}_server() {{",
        f'    rpc_wait_for_server("{service.name}");',
        "}",
        f"mstring get_{service.name}_endpoint_name() {{",
        f'    return "{service.name}";',
        "}",
        ""
    ])

    # Declare functions
    for function in service.functions:

        # Define the function
        arg_decl = ", ".join([f"{arg.type_cpp} {arg.name}" for arg in function.args])
        lines.append(f"{function.cpp_return_type} {function.name}({arg_decl}) {{")
        lines.append("    ArgList _args;")
        lines.append("    ArgList _returns;")

        # Flags
        flag_mask_parts = [RPC_FLAGS_MAP.get(f, "0") for f in function.flags if f in RPC_FLAGS_MAP]
        flag_mask = " | ".join(flag_mask_parts) if flag_mask_parts else "0"

        # RPC Call
        call_args = extract_arguments(function, lines, get=False)
        lines.append(f'    rpc_call("{service.name}", "{function.name}", &_args, &_returns, {flag_mask});')

        # Handle returns
        if function.is_multireturn:
            lines.append(f"    {function.cpp_return_type} _ret{{}};")
            wire_index = 0
            for i, r_type in enumerate(function.return_types):
                get_fn = GET_FUNC_MAP.get(r_type)
                if get_fn:
                    lines.append(f"    _ret.v{i} = _returns.{get_fn}({wire_index});")
                    wire_index += 1
                elif find_rpc_struct(r_type) is not None:
                    wire_index = emit_rpc_get(
                        lines, "_returns", ".", f"_ret.v{i}", r_type, wire_index
                    )
                else:
                    field_type = idl_to_cpp(r_type)
                    lines.append(f"    const void* _ret_blob_{i} = _returns.get_blob({wire_index});")
                    lines.append(f"    if (_ret_blob_{i} != nullptr) _ret.v{i} = *(({field_type} const*)_ret_blob_{i});")
                    wire_index += 1
            lines.append("    return _ret;")
        elif function.cpp_return_type != "void":
            get_fn = GET_FUNC_MAP.get(function.return_types[0])
            if get_fn:
                lines.append(f"    return _returns.{get_fn}(0);")
            elif find_rpc_struct(function.return_types[0]) is not None:
                return_type = function.return_types[0]
                lines.append(f"    {return_type} _ret{{}};")
                emit_rpc_get(
                    lines, "_returns", ".", "_ret", return_type, 0
                )
                lines.append("    return _ret;")
            else:
                lines.append("    const void* _ret_blob = _returns.get_blob(0);")
                lines.append(f"    if (_ret_blob != nullptr) return *(({function.cpp_return_type} const*)_ret_blob);")
                lines.append(f"    return {default_cpp_value_expr(function.cpp_return_type)};")
        else:
            lines.append("    return;")
        lines.append("}")
        lines.append("")

    # Generate Event Client
    if service.events:
        lines.append("")
        lines.append("// Static pointer to the handler (@todo come back to)")
        lines.append(f"static EventHandler_{service.name}* g_event_handler = nullptr;")
        lines.append("")

        lines.append(f"bool EventHandler_{service.name}::try_setup_self() {'{'}")
        lines.append("")
        lines.append(" 	// Already setup")
        lines.append(" 	if (m_endpoint != 0)")
        lines.append(" 		return false;")
        lines.append("")
        lines.append(" 	// Endpoint not ready")
        lines.append(f" 	uint64_t endpoint = open_endpoint(get_{service.name}_endpoint_name().c_str());")
        lines.append(" 	if (endpoint == 0)")
        lines.append(" 		return false;")
        lines.append("")
        lines.append(" 	// Register event listener")
        lines.append(" 	close_endpoint(endpoint);")
        lines.append(f" 	m_endpoint = register_{service.name}_event_listener(this);")
        lines.append("")
        lines.append(" 	return true;")
        lines.append(" }")
        lines.append("")
        lines.append(f"bool EventHandler_{service.name}::process_next() {'{'}")
        lines.append("")
        lines.append("if (!m_endpoint)")
        lines.append("     return  false;")
        lines.append(" return rpc_server_process_next(m_endpoint, false);")
        lines.append("}")
        lines.append("")


        # Wrapper functions for each event that call the handler
        for event in service.events:
            lines.append(f"static void {event.name}_wrapper(ArgList* _args, ArgList* _returns) {{")
            lines.append( "    if (!g_event_handler) return;")
            call_args = extract_arguments(event, lines, get=True)   # reuse existing helper
            lines.append(f"    g_event_handler->{event.name}({', '.join(call_args)});")
            lines.append( "}")
            lines.append("")


        # Main loop
        lines.append(f"uint64_t register_{service.name}_event_listener(EventHandler_{service.name}* handler) {{")
        lines.append( "    g_event_handler = handler;")
        lines.append(f"    mstring client_endpoint = mstring(\"{service.name}_event_listener\") + mstring(MaxOS::KPI::processes::pid());")
        lines.append( "")

        # Register handlers for each event
        for event in service.events:
            lines.append(f'    register_function("{event.name}", {event.name}_wrapper);')
            lines.append("")

        # Subscribe to all events on the server
        lines.append("    ArgList _args;")
        lines.append(f"    _args.push_string(client_endpoint);")
        for event in service.events:
            lines.append(f'    _args.push_string("{event.name}");')
        lines.append(f'    rpc_call("{service.name}", "_subscribe_events", &_args, nullptr, (size_t)RPCMEssageFlags::ONE_WAY);')
        lines.append("")

        lines.append("   return create_endpoint(client_endpoint.c_str());")
        lines.append("}")
        lines.append( "")
        lines.append(f"void run_{service.name}_event_listener(EventHandler_{service.name}* handler) {{")
        lines.append(f"    while (!handler->try_setup_self()) {'{}'}")
        lines.append(f"    rpc_server_loop(register_{service.name}_event_listener(handler));")
        lines.append( "}")

    output_path.write_text("\n".join(lines))

# MAIN

def process_file(file_path: Path):

    # parse the file
    log(f"Processing {file_path}")
    try:
        service = parse_rpc_file(file_path)
    except Exception as e:
        log(f"[ERROR] Failed to parse {file_path}: {e}")
        return

    global RPC_STRUCTS, RPC_ENUMS, RPC_CONSTANTS
    include_dir = file_path.parent / "include"
    RPC_STRUCTS, RPC_ENUMS, RPC_CONSTANTS = parse_rpc_structs(include_dir)
    log(
        f"  Loaded {len(RPC_STRUCTS)} struct aliases and "
        f"{len(RPC_ENUMS)} enums from {include_dir}"
    )

    log(f"  Service class: {service.name}")
    log(f"  Path:    {service.path_raw}")

    # Directory setup
    lib_name = service.source_file.parent.name
    folder = file_path.parent
    inc_dir = folder / "include" / lib_name /  service.clean_path
    src_dir = folder / "src" / service.clean_path
    inc_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    include_prefix = f"{lib_name}/{service.clean_path}/" if service.clean_path else ""

    # If this is a service class directive (class header + service class ...), produce server/client classes
    if service.class_header and service.class_name:
        generate_service_class_files(service, inc_dir, src_dir)
        return

    # Otherwise fallback to the older RPC generation behavior
    log("  Generating standard RPC service files...")
    files = {
        "types_h": inc_dir / f"{service.name}_types.h",
        "srv_h":   inc_dir / f"{service.name}_server.h",
        "cli_h":   inc_dir / f"{service.name}_client.h",
        "srv_cpp": src_dir / f"{service.name}_server.cpp",
        "cli_cpp": src_dir / f"{service.name}_client.cpp",
    }

    generate_types_header(service, files["types_h"])
    generate_server_header(service, files["srv_h"], include_prefix)
    generate_client_header(service, files["cli_h"], include_prefix)
    generate_server_source(service, files["srv_cpp"], include_prefix)
    generate_client_source(service, files["cli_cpp"], include_prefix)

def main():
    log("Scanning for .rpc files...")
    rpc_files = list(ROOT_DIR.rglob("*.rpc"))

    # No files found
    if not rpc_files:
        log("No .rpc files found.")
        return

    # Process each file
    for f in rpc_files:
        process_file(f)

    log("Done.")

if __name__ == "__main__":
    main()
