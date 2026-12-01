"""Build small, valid multi-colour Bambu 3MF projects programmatically.

Used by ``doctor --probe`` and the tests. The layout copies what Bambu Studio
itself writes: one top-level object made of ``<components>`` that point into
``3D/Objects/object_1.model``, a ``model_settings.config`` giving each part its
own ``extruder``, and a full X1 Carbon ``project_settings.config`` (packaged as
``data/x1c_project_settings.json``).
"""

from __future__ import annotations

import json
import os
import zipfile
from importlib import resources
from typing import Any

from cli_anything.bambustudio.core.threemf import FEATURE_KEYS

APP_STAMP = "BambuStudio-02.07.01.62"

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
 <Default Extension="png" ContentType="image/png"/>
 <Default Extension="gcode" ContentType="text/x.gcode"/>
</Types>
"""

RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

MODEL_RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

NS = (
    'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
    'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
    'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p"'
)

MAIN_NS = 'unit="millimeter" xml:lang="en-US" ' + NS


def template_settings() -> dict[str, Any]:
    with (
        resources.files("cli_anything.bambustudio")
        .joinpath("data/x1c_project_settings.json")
        .open("r", encoding="utf-8") as fh
    ):
        return json.load(fh)


def box_mesh(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> str:
    v = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]  # fmt: skip
    t = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
        (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
    ]  # fmt: skip
    vs = "".join(f'     <vertex x="{a:g}" y="{b:g}" z="{c:g}"/>\n' for a, b, c in v)
    ts = "".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>\n' for a, b, c in t)
    return f"   <mesh>\n    <vertices>\n{vs}    </vertices>\n    <triangles>\n{ts}    </triangles>\n   </mesh>\n"


def build_multicolour_3mf(
    out_path: str,
    part_filaments: tuple[int, ...] = (1, 2),
    colours: tuple[str, ...] = ("#E58F3A", "#161616", "#F2F0EA", "#A9551D"),
    global_feature_filament: int = 0,
    size_mm: float = 12.0,
    height_mm: float = 1.6,
    application: str = APP_STAMP,
) -> str:
    """One object, one box part per entry of ``part_filaments`` laid side by side.

    ``global_feature_filament`` > 0 writes that value into the global
    ``wall_filament``/``sparse_infill_filament``/``solid_infill_filament`` – the
    setting that makes Bambu Studio >= 02.09 collapse every part onto it.
    """
    settings = template_settings()
    n = len(settings.get("filament_settings_id") or [1])
    for i, c in enumerate(colours[:n]):
        settings["filament_colour"][i] = c
    for k in FEATURE_KEYS:
        settings[k] = str(global_feature_filament)
    settings["enable_prime_tower"] = "0"

    gap = 4.0
    count = len(part_filaments)
    total = count * size_mm + (count - 1) * gap
    objects = []
    for i in range(count):
        x0 = -total / 2 + i * (size_mm + gap)
        objects.append(
            f'  <object id="{i + 1}" p:UUID="0000000{i + 1}-81cb-4c03-9d28-80fed5dfa1dc" type="model">\n'
            + box_mesh(x0, -size_mm / 2, -height_mm / 2, x0 + size_mm, size_mm / 2, height_mm / 2)
            + "  </object>\n"
        )
    sub_model = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<model unit="millimeter" xml:lang="en-US" {NS}>\n'
        ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n'
        + "".join(objects)
        + " </resources>\n <build/>\n</model>\n"
    )
    top_id = count + 1
    comps = "".join(
        f'    <component p:path="/3D/Objects/object_1.model" objectid="{i + 1}" '
        f'p:UUID="000{i + 1}0000-b206-40ff-9872-83e8017abed1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
        for i in range(count)
    )
    main_model = (
        "<?xml version='1.0' encoding='UTF-8'?>\n"
        f"<model {MAIN_NS}>\n"
        f' <metadata name="Application">{application}</metadata>\n'
        ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
        " <resources>\n"
        f'  <object id="{top_id}" p:UUID="00000001-61cb-4c03-9d28-80fed5dfa1dc" type="model">\n'
        f"   <components>\n{comps}   </components>\n  </object>\n"
        " </resources>\n"
        ' <build p:UUID="2c7c17d8-22b5-4d84-8835-1976022ea369">\n'
        f'  <item objectid="{top_id}" p:UUID="00000002-b1ec-4553-aec9-835e5b724bb4" '
        f'transform="1 0 0 0 1 0 0 0 1 128 128 {height_mm / 2:g}" printable="1"/>\n'
        " </build>\n</model>\n"
    )
    parts = "".join(
        f'    <part id="{i + 1}" subtype="normal_part">\n'
        f'      <metadata key="name" value="part_{i + 1}_f{f}"/>\n'
        '      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n'
        f'      <metadata key="extruder" value="{f}"/>\n'
        "    </part>\n"
        for i, f in enumerate(part_filaments)
    )
    model_settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n'
        f'  <object id="{top_id}">\n'
        '    <metadata key="name" value="probe"/>\n'
        f'    <metadata key="extruder" value="{part_filaments[0]}"/>\n'
        + parts
        + "  </object>\n  <plate>\n"
        '    <metadata key="plater_id" value="1"/>\n'
        '    <metadata key="plater_name" value="probe"/>\n'
        '    <metadata key="locked" value="false"/>\n'
        "    <model_instance>\n"
        f'      <metadata key="object_id" value="{top_id}"/>\n'
        '      <metadata key="instance_id" value="0"/>\n'
        '      <metadata key="identify_id" value="100"/>\n'
        "    </model_instance>\n  </plate>\n"
        "  <assemble>\n"
        f'   <assemble_item object_id="{top_id}" instance_id="0" '
        f'transform="1 0 0 0 1 0 0 0 1 0 0 {height_mm / 2:g}" offset="0 0 0"/>\n'
        "  </assemble>\n</config>\n"
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("_rels/.rels", RELS)
        zf.writestr("3D/3dmodel.model", main_model)
        zf.writestr("3D/_rels/3dmodel.model.rels", MODEL_RELS)
        zf.writestr("3D/Objects/object_1.model", sub_model)
        zf.writestr("Metadata/model_settings.config", model_settings)
        zf.writestr("Metadata/project_settings.config", json.dumps(settings, indent=4) + "\n")
    return out_path
