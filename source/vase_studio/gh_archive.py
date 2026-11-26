# -*- coding: utf-8 -*-
"""Write a small, editable Grasshopper definition without launching Rhino.

Only the standard library is used.  The archive contains original native
panels/sliders, a GhPython component with its complete editable source, and
wired result parameters.  This module writes serialization records; it does
not instantiate or solve Grasshopper components.

The binary layout is GH_IO's raw-DEFLATE archive format.  Component records
follow McNeel's public GhPython Read/Write implementation and sample archives.
See the package's research/validation notes for provenance and limitations.
"""

from datetime import datetime, timezone
from pathlib import Path
import math
import re
import struct
import uuid
import zlib


_PYTHON = "410755b1-224a-4c1e-a407-bf32fb45ea7e"
_PYTHON_LIBRARY = "16cf80bc-9018-cbdb-2238-976eb17fd30d"
_SCRIPT_VARIABLE = "84fa917c-1ed8-4db3-8be1-7bdc4a6495a2"
_GENERIC = "8ec86459-bf01-4409-baee-174d0d2b13d0"
_STRING = "3ede854e-c753-40eb-84cb-b48008f14fd4"
_PANEL = "59e0b89a-e487-49f8-bab8-b5bab16be14c"
_SLIDER = "57da07bd-ecab-415d-9d86-af36d7073abc"
_NO_CHANGE_HINT = "35915213-5534-4277-81b8-1bdc9e7383d2"


def _string(value):
    """BinaryWriter.Write(string): 7-bit encoded UTF-8 byte length."""
    raw = value.encode("utf-8")
    length = len(raw)
    prefix = bytearray()
    while length >= 128:
        prefix.append((length & 127) | 128)
        length >>= 7
    prefix.append(length)
    return bytes(prefix) + raw


def _item(name, type_code, value, index=-1):
    return (name, index, type_code, value)


def _chunk(name, items=(), children=(), index=-1):
    return {"name": name, "index": index, "items": list(items),
            "children": list(children)}


def _encode_item(item):
    name, index, code, value = item
    header = _string(name) + struct.pack("<ii", index, code)
    formats = {1: "?", 3: "i", 5: "f", 6: "d", 8: "q",
               30: "2i", 31: "2f", 35: "4f", 80: "3i"}
    if code == 9:
        payload = uuid.UUID(str(value)).bytes_le
    elif code == 10:
        payload = _string(value)
    elif code in formats:
        values = value if isinstance(value, (tuple, list)) else (value,)
        payload = struct.pack("<" + formats[code], *values)
    else:
        raise ValueError("Unsupported GH archive primitive: %s" % code)
    return header + payload


def _encode_chunk(chunk):
    result = [_string(chunk["name"]),
              struct.pack("<iii", chunk["index"], len(chunk["items"]),
                          len(chunk["children"]))]
    result.extend(_encode_item(item) for item in chunk["items"])
    result.extend(_encode_chunk(child) for child in chunk["children"])
    return b"".join(result)


def _guid():
    return str(uuid.uuid4())


def _attributes(x, y, width, height, component=False):
    pivot = (x + width / 2.0, y + height / 2.0) if component else (x, y)
    return _chunk("Attributes", [
        _item("Bounds", 35, (x, y, width, height)),
        _item("Pivot", 31, pivot),
    ])


def _object(component_id, name, container, library=None):
    items = [_item("GUID", 9, component_id), _item("Name", 10, name)]
    if library:
        items.append(_item("Lib", 9, library))
    return _chunk("Object", items, [container])


def _panel(nickname, value, identity, x, y, width=350, height=82,
           source=None, description=None):
    items = [
        _item("Description", 10, description or "A panel for String values"),
        _item("InstanceGuid", 9, identity),
        _item("Name", 10, "Panel"),
        _item("NickName", 10, nickname),
        _item("Optional", 1, False),
        _item("ScrollRatio", 6, 0.0),
        _item("SourceCount", 3, int(source is not None)),
        _item("UserText", 10, str(value)),
    ]
    if source:
        items.append(_item("Source", 9, source, 0))
    properties = _chunk("PanelProperties", [
        _item("Alignment", 3, 0),
        _item("DrawIndices", 1, False),
        _item("DrawPaths", 1, False),
        # A multiline JSON document must remain ONE string, not many inputs.
        _item("Multiline", 1, True),
        # Keep JSON escapes and Windows file paths literal.
        _item("SpecialCodes", 1, False),
        _item("Stream", 1, False),
        _item("Wrap", 1, True),
    ])
    return _object(_PANEL, "Panel", _chunk("Container", items, [
        _attributes(x, y, width, height), properties]))


def _slider(spec, identity, x, y):
    value = float(spec.get("value", 1.0))
    minimum = float(spec.get("min", 0.1))
    maximum = float(spec.get("max", 3.0))
    if not all(math.isfinite(n) for n in (value, minimum, maximum)):
        raise ValueError("Slider values must be finite")
    if minimum >= maximum or not minimum <= value <= maximum:
        raise ValueError("Slider value must be within min < max")
    items = [
        _item("Description", 10, str(spec.get("description", "Numeric input"))),
        _item("InstanceGuid", 9, identity),
        _item("Name", 10, "Number Slider"),
        _item("NickName", 10, spec["name"]),
        _item("Optional", 1, False),
        _item("SourceCount", 3, 0),
    ]
    slider = _chunk("Slider", [
        _item("Digits", 3, 3),
        _item("GripDisplay", 3, 1),
        _item("Interval", 3, 0),
        _item("Max", 6, maximum),
        _item("Min", 6, minimum),
        _item("Value", 6, value),
    ])
    return _object(_SLIDER, "Number Slider", _chunk("Container", items, [
        _attributes(x, y, 350, 20), slider]))


def _parameter(spec, identity, x, y, source=None, is_input=False):
    name = spec["name"]
    items = [
        _item("Description", 10, str(spec.get("description", name))),
        _item("InstanceGuid", 9, identity),
        _item("Name", 10, "Output" if name == "out" else name),
        _item("NickName", 10, name),
        _item("Optional", 1, bool(is_input)),
        _item("SourceCount", 3, int(source is not None)),
    ]
    if source:
        items.append(_item("Source", 9, source, 0))
    if is_input:
        items.extend([
            _item("AllowTreeAccess", 1, True),
            _item("ScriptParamAccess", 3, 0),
            _item("ShowTypeHints", 1, True),
            _item("TypeHintID", 9, _NO_CHANGE_HINT),
        ])
    return _chunk("InputParam" if is_input else "OutputParam", items, [
        _attributes(x, y, 110, 20)])


def _generic_result(spec, identity, source, x, y):
    # A standalone native Generic Data parameter retains the actual Rhino
    # geometry.  It is not a panel containing a geometry's string description.
    container = _parameter(spec, identity, x, y, source)
    container["name"] = "Container"
    return _object(_GENERIC, "Generic Data", container)


def _validate_specs(inputs, outputs):
    names = []
    for spec in inputs + outputs:
        name = spec.get("name", "")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
            raise ValueError("GH input/output names must be Python identifiers")
        if name == "out":
            raise ValueError("'out' is reserved for GhPython execution logging")
        names.append(name)
    if len(names) != len(set(names)):
        raise ValueError("GH input/output names must be unique")
    for spec in inputs:
        if spec.get("kind", "text") not in ("text", "number"):
            raise ValueError("GH input kind must be 'text' or 'number'")


def write_gh(path, script_code, inputs, outputs):
    """Write an editable binary ``.gh`` definition and return its manifest.

    ``inputs``: dictionaries with name, value, kind (text/number), description;
    number inputs may also provide min/max.  ``outputs``: dictionaries with
    name, description and optional kind (text => panel; other => native
    Generic Data parameter).  Gcode and Info default to text panels.

    The script must use IronPython-compatible syntax for legacy GhPython.
    Archive parsing and component solving are separate validation stages;
    successful writing does not assert that Rhino has solved this definition.
    """
    path = Path(path)
    if path.suffix.lower() != ".gh":
        raise ValueError("Grasshopper archive output must have a .gh extension")
    if not isinstance(script_code, str) or not script_code.strip():
        raise ValueError("A complete GhPython script is required")
    inputs, outputs = [dict(s) for s in inputs], [dict(s) for s in outputs]
    _validate_specs(inputs, outputs)
    objects = []
    sources = [_guid() for _ in inputs]
    output_specs = [{"name": "out", "description": "GhPython execution log"}] + outputs
    output_ids = [_guid() for _ in output_specs]
    script_id = _guid()

    objects.append(_panel("Vase Studio | editable rebuild", 
        "INPUTS -> EDITABLE PYTHON -> RESULTS\n\n"
        "Edit the input panels or ModelScale slider to rebuild.\n"
        "Double-click the Python component to inspect its complete source.\n"
        "Keep this .gh beside its exported source folder.\n"
        "Requires Rhino / Grasshopper + GhPython and CPython with NumPy.",
        _guid(), 40, 20, width=350, height=140))

    for index, (spec, identity) in enumerate(zip(inputs, sources)):
        y = 200 + index * 122
        if spec.get("kind", "text") == "number":
            objects.append(_slider(spec, identity, 40, y))
        else:
            objects.append(_panel(spec["name"], spec.get("value", ""), identity,
                                  40, y, description=spec.get("description")))

    parameter_items = [_item("InputCount", 3, len(inputs)),
                       _item("OutputCount", 3, len(output_specs))]
    parameter_items.extend(_item("InputId", 9, _SCRIPT_VARIABLE, i)
                           for i in range(len(inputs)))
    parameter_items.extend(_item("OutputId", 9, _STRING if i == 0 else _GENERIC, i)
                           for i in range(len(output_specs)))
    parameters = []
    for i, (spec, source) in enumerate(zip(inputs, sources)):
        parameter = _parameter(spec, _guid(), 470, 275 + i * 28,
                               source=source, is_input=True)
        parameter["index"] = i
        parameters.append(parameter)
    for i, (spec, identity) in enumerate(zip(output_specs, output_ids)):
        parameter = _parameter(spec, identity, 665, 275 + i * 28)
        parameter["index"] = i
        parameters.append(parameter)
    height = max(len(inputs), len(output_specs), 2) * 28 + 20
    script = _chunk("Container", [
        _item("Description", 10, "Rebuild Vase Studio geometry and G-code from editable inputs"),
        # This hides only the special source-code input, not the user inputs.
        _item("HideInput", 1, True),
        _item("CodeInput", 10, script_code),
        _item("HideOutput", 1, False),
        _item("InstanceGuid", 9, script_id),
        _item("Name", 10, "Python Script"),
        _item("NickName", 10, "Vase Studio | Rebuild"),
    ], [_attributes(470, 265, 305, height, component=True),
        _chunk("ParameterData", parameter_items, parameters)])
    objects.append(_object(_PYTHON, "Python Script", script, _PYTHON_LIBRARY))

    result_manifest = []
    for i, (spec, source) in enumerate(zip(output_specs, output_ids)):
        target_id = _guid()
        y = 200 + i * 110
        is_text = spec.get("kind", "text" if spec["name"] in ("out", "Gcode", "Info") else "geometry") == "text"
        if is_text:
            objects.append(_panel(spec["name"], "", target_id, 875, y,
                                  source=source, description=spec.get("description")))
        else:
            objects.append(_generic_result(spec, target_id, source, 875, y))
        result_manifest.append({"name": spec["name"], "parameter_guid": source,
                                "target_guid": target_id, "kind": "panel" if is_text else "generic"})

    for i, obj in enumerate(objects):
        obj["index"] = i
    epoch = datetime(1, 1, 1, tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - epoch
    ticks = (delta.days * 86400 + delta.seconds) * 10000000 + delta.microseconds * 10
    definition = _chunk("Definition", [_item("plugin_version", 80, (0, 9, 62))], [
        _chunk("DocumentHeader", [
            _item("DocumentID", 9, _guid()),
            _item("Preview", 10, "Shaded"),
            _item("PreviewMeshType", 3, 1),
        ]),
        _chunk("DefinitionProperties", [
            _item("Date", 8, ticks),
            _item("Description", 10, "Editable Vase Studio source graph; exported offline"),
            _item("Name", 10, path.name),
        ], [
            _chunk("Revisions", [_item("RevisionCount", 3, 0)]),
            _chunk("Projection", [_item("Target", 30, (0, 0)), _item("Zoom", 5, 0.75)]),
            _chunk("Views", [_item("ViewCount", 3, 0)]),
        ]),
        _chunk("GHALibraries", [_item("Count", 3, 1)], [
            _chunk("Library", [
                _item("Author", 10, "Robert McNeel and Associates"),
                _item("Id", 9, _PYTHON_LIBRARY),
                _item("Name", 10, "Python Interpreter"),
                # Earliest published sample implementing the serialized ZUI
                # component. Newer GhPython versions retain this component ID.
                _item("Version", 10, "0.5.101.0"),
            ], index=0),
        ]),
        _chunk("DefinitionObjects", [_item("ObjectCount", 3, len(objects))], objects),
    ])
    archive = _chunk("Root", [_item("ArchiveVersion", 80, (0, 2, 2))], [definition])
    raw = _encode_chunk(archive)
    compressor = zlib.compressobj(level=9, wbits=-15)
    compressed = compressor.compress(raw) + compressor.flush()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(compressed)
    return {"path": str(path), "object_count": len(objects),
            "source_link_count": len(inputs) + len(output_specs),
            "script_guid": script_id, "inputs": [s["name"] for s in inputs],
            "outputs": result_manifest, "script_characters": len(script_code),
            "compressed_bytes": len(compressed), "archive_bytes": len(raw),
            "runtime_evaluation_verified": False}
