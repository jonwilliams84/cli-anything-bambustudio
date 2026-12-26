"""Data layer: read and rewrite Bambu Studio 3MF archives directly.

A Bambu 3MF is a ZIP. The parts this harness cares about:

* ``3D/3dmodel.model`` – core 3MF XML. ``<metadata name="Application">`` is the
  ``BambuStudio-xx.xx.xx.xx`` stamp; Bambu Studio only treats a file as a Bambu
  project (and loads its settings) when this stamp starts with ``BambuStudio``.
  Objects are ``<components>`` pointing into ``3D/Objects/object_N.model``.
* ``Metadata/project_settings.config`` – JSON, the full print/printer/filament
  config. Per-filament values are arrays indexed by filament slot (0-based);
  scalars are strings.
* ``Metadata/model_settings.config`` – XML: per-object / per-part metadata
  (``name``, ``extruder``, feature filaments...) and ``<plate>`` membership.
* ``Metadata/slice_info.config`` – XML, only in sliced exports: per-plate
  prediction, weight and the filaments actually used.
* ``Metadata/plate_N.png`` / ``plate_N.gcode`` – thumbnails and G-code, only in
  sliced exports.

Rewrites keep every other entry byte-for-byte and are written atomically.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import xml.etree.ElementTree as ET  # nosec B405 - used only to BUILD/serialise XML, never to parse untrusted input  # noqa: S405
import zipfile
from typing import Any

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

MODEL_PATH = "3D/3dmodel.model"
PROJECT_SETTINGS = "Metadata/project_settings.config"
MODEL_SETTINGS = "Metadata/model_settings.config"
SLICE_INFO = "Metadata/slice_info.config"

CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PROD_NS = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"

# Per-feature filament overrides. Global values > 0 in project_settings override
# every part's own filament in Bambu Studio >= 02.09 (see BAMBUSTUDIO.md).
FEATURE_KEYS = ("wall_filament", "sparse_infill_filament", "solid_infill_filament")

PART_SUBTYPES = (
    "normal_part",
    "modifier_part",
    "negative_part",
    "support_blocker",
    "support_enforcer",
)


class ThreeMFError(RuntimeError):
    pass


def _parse_xml(data: bytes, entry: str):
    """Parse untrusted 3MF XML with defusedxml; surface rejections as ThreeMFError.

    defusedxml raises DefusedXmlException (e.g. EntitiesForbidden for a DOCTYPE
    entity declaration) and ParseError for malformed XML; both must reach the
    CLI as a clean error, not a traceback.
    """
    try:
        return SafeET.fromstring(data)
    except (DefusedXmlException, SafeET.ParseError) as exc:
        raise ThreeMFError(f"{entry} is not valid XML: {exc}") from exc


def _int(v: Any, default: int | None = None) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


class Project3MF:
    """A 3MF archive held in memory; mutations are staged until :meth:`save`."""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        if not os.path.isfile(self.path):
            raise ThreeMFError(f"no such file: {path}")
        try:
            with zipfile.ZipFile(self.path) as zf:
                self._infos = zf.infolist()
                self._data = {i.filename: zf.read(i.filename) for i in self._infos}
        except zipfile.BadZipFile as exc:
            raise ThreeMFError(f"{path} is not a 3MF (not a ZIP archive)") from exc
        if MODEL_PATH not in self._data:
            raise ThreeMFError(f"{path} has no {MODEL_PATH}; not a 3MF")
        self.modified = False

    # ── raw access ──────────────────────────────────────────────────────
    def names(self) -> list[str]:
        return [i.filename for i in self._infos]

    def has(self, name: str) -> bool:
        return name in self._data

    def read(self, name: str) -> bytes:
        if name not in self._data:
            raise ThreeMFError(f"{os.path.basename(self.path)} has no entry {name}")
        return self._data[name]

    def replace(self, name: str, data: bytes) -> None:
        if name not in self._data:
            self._infos.append(zipfile.ZipInfo(name))
        self._data[name] = data
        self.modified = True

    def remove(self, name: str) -> bool:
        if name not in self._data:
            return False
        del self._data[name]
        self._infos = [i for i in self._infos if i.filename != name]
        self.modified = True
        return True

    def snapshot(self) -> bytes:
        """Serialised archive bytes (used for undo)."""
        buf = io.BytesIO()
        self._write(buf)
        return buf.getvalue()

    def _write(self, fh) -> None:
        with zipfile.ZipFile(fh, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in self._infos:
                zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = info.external_attr
                zout.writestr(zi, self._data[info.filename])

    def save(self, out_path: str | None = None) -> str:
        target = os.path.abspath(out_path or self.path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".bs3mf-", suffix=".tmp", dir=os.path.dirname(target))
        try:
            with os.fdopen(fd, "wb") as fh:
                self._write(fh)
            os.replace(tmp, target)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        self.path = target
        self.modified = False
        return target

    # ── typed views ─────────────────────────────────────────────────────
    def project_settings(self) -> dict[str, Any]:
        if not self.has(PROJECT_SETTINGS):
            return {}
        try:
            return json.loads(self.read(PROJECT_SETTINGS).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ThreeMFError(f"{PROJECT_SETTINGS} is not valid JSON: {exc}") from exc

    def set_project_settings(self, data: dict[str, Any]) -> None:
        self.replace(
            PROJECT_SETTINGS,
            (json.dumps(data, indent=4, ensure_ascii=False) + "\n").encode("utf-8"),
        )

    def model_settings_root(self):
        if not self.has(MODEL_SETTINGS):
            return None
        return _parse_xml(self.read(MODEL_SETTINGS), MODEL_SETTINGS)

    def set_model_settings_root(self, root) -> None:
        body = ET.tostring(root, encoding="unicode")
        self.replace(
            MODEL_SETTINGS,
            ('<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n").encode("utf-8"),
        )

    def model_settings(self) -> dict[str, Any]:
        root = self.model_settings_root()
        return parse_model_settings(root) if root is not None else {"objects": [], "plates": []}

    def application(self) -> str | None:
        return parse_application(self.read(MODEL_PATH))

    def slice_info(self) -> dict[str, Any] | None:
        if not self.has(SLICE_INFO):
            return None
        return parse_slice_info(self.read(SLICE_INFO))

    def painted_objects(self) -> set[tuple[str, int]]:
        """(model file, object id) pairs whose triangles carry MMU paint (``paint_color``)."""
        out: set[tuple[str, int]] = set()
        for name in self.names():
            if not name.endswith(".model"):
                continue
            data = self._data[name]
            if b"paint_color" not in data:
                continue
            try:
                current: int | None = None
                for _ev, el in SafeET.iterparse(io.BytesIO(data), events=("start",)):
                    if el.tag == f"{{{CORE_NS}}}object":
                        current = _int(el.get("id"))
                    elif el.tag == f"{{{CORE_NS}}}triangle" and el.get("paint_color"):
                        out.add(("/" + name, current))
            except (DefusedXmlException, SafeET.ParseError) as exc:
                raise ThreeMFError(f"{name} is not valid XML: {exc}") from exc
        return out

    def components(self) -> dict[int, list[dict[str, Any]]]:
        """Top-level object id -> [{path, objectid}] from 3D/3dmodel.model."""
        root = _parse_xml(self.read(MODEL_PATH), MODEL_PATH)
        res: dict[int, list[dict[str, Any]]] = {}
        for obj in root.iter(f"{{{CORE_NS}}}object"):
            oid = _int(obj.get("id"))
            comps = []
            for c in obj.iter(f"{{{CORE_NS}}}component"):
                comps.append(
                    {
                        "path": c.get(f"{{{PROD_NS}}}path") or "/" + MODEL_PATH,
                        "objectid": _int(c.get("objectid")),
                    }
                )
            if comps:
                res[oid] = comps
        return res


# ── parsers (pure functions; unit-tested on synthetic XML) ───────────────


def parse_application(model_xml: bytes) -> str | None:
    root = _parse_xml(model_xml, MODEL_PATH)
    for md in root.findall(f"{{{CORE_NS}}}metadata"):
        if md.get("name") == "Application":
            return (md.text or "").strip() or None
    return None


def _metadata_map(el) -> dict[str, str]:
    out: dict[str, str] = {}
    for md in el.findall("metadata"):
        key = md.get("key")
        if key is not None:
            out[key] = md.get("value", "")
        else:  # e.g. <metadata face_count="123"/>
            for k, v in md.attrib.items():
                out[k] = v
    return out


def parse_model_settings(root) -> dict[str, Any]:
    objects = []
    for obj in root.findall("object"):
        md = _metadata_map(obj)
        parts = []
        for part in obj.findall("part"):
            pmd = _metadata_map(part)
            parts.append(
                {
                    "id": _int(part.get("id")),
                    "subtype": part.get("subtype", "normal_part"),
                    "name": pmd.get("name", ""),
                    "extruder": _int(pmd.get("extruder")),
                    "metadata": pmd,
                }
            )
        objects.append(
            {
                "id": _int(obj.get("id")),
                "name": md.get("name", ""),
                "extruder": _int(md.get("extruder")),
                "metadata": md,
                "parts": parts,
            }
        )
    plates = []
    for plate in root.findall("plate"):
        md = _metadata_map(plate)
        instances = []
        for inst in plate.findall("model_instance"):
            imd = _metadata_map(inst)
            instances.append(
                {
                    "object_id": _int(imd.get("object_id")),
                    "instance_id": _int(imd.get("instance_id")),
                    "identify_id": _int(imd.get("identify_id")),
                }
            )
        plates.append(
            {
                "id": _int(md.get("plater_id")),
                "name": md.get("plater_name", ""),
                "locked": md.get("locked", "false") == "true",
                "metadata": md,
                "instances": instances,
            }
        )
    return {"objects": objects, "plates": plates}


def parse_slice_info(xml: bytes) -> dict[str, Any]:
    root = _parse_xml(xml, SLICE_INFO)
    header = {h.get("key"): h.get("value") for h in root.iter("header_item")}
    plates = []
    for plate in root.findall("plate"):
        md = _metadata_map(plate)
        filaments = []
        for f in plate.findall("filament"):
            filaments.append(
                {
                    "id": _int(f.get("id")),
                    "type": f.get("type"),
                    "color": f.get("color"),
                    "filament_id": f.get("tray_info_idx"),
                    "used_g": float(f.get("used_g") or 0),
                    "used_m": float(f.get("used_m") or 0),
                    "used_for_object": f.get("used_for_object"),
                    "used_for_support": f.get("used_for_support"),
                }
            )
        plates.append(
            {
                "index": _int(md.get("index")),
                "prediction_s": _int(md.get("prediction"), 0),
                "weight_g": float(md.get("weight") or 0),
                "support_used": md.get("support_used") == "true",
                "filament_maps": md.get("filament_maps"),
                "objects": [o.get("name") for o in plate.findall("object")],
                "filaments": filaments,
                "warnings": [
                    {
                        "msg": w.get("msg"),
                        "level": w.get("level"),
                        "error_code": w.get("error_code"),
                    }
                    for w in plate.findall("warning")
                ],
            }
        )
    return {
        "client_version": header.get("X-BBL-Client-Version"),
        "header": header,
        "plates": plates,
    }
