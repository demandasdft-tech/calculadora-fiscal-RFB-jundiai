import hashlib
import io
import json
import re
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import httpx
from lxml import etree

from app.engine_manager import get_runtime_root


class _LinkExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: List[Tuple[str, str]] = []
        self._curr_href: Optional[str] = None
        self._curr_text: List[str] = []

    def handle_starttag(self, tag: str, attrs):
        if tag.lower() == "a":
            attr_map = dict(attrs)
            self._curr_href = attr_map.get("href")
            self._curr_text = []

    def handle_data(self, data: str):
        if self._curr_href is not None:
            self._curr_text.append(data)

    def handle_endtag(self, tag: str):
        if tag.lower() == "a" and self._curr_href is not None:
            text = " ".join("".join(self._curr_text).split())
            self.links.append((self._curr_href, text))
            self._curr_href = None
            self._curr_text = []


def get_schemas_root() -> Path:
    root = get_runtime_root() / "schemas" / "nfse"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_manifest_path() -> Path:
    return get_schemas_root() / "manifest.json"


def load_manifest() -> Dict[str, Any]:
    path = get_manifest_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"last_check": None, "versions": {}}


def save_manifest(manifest: Dict[str, Any]):
    get_manifest_path().write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _find_xsd_files(folder: Path) -> List[Path]:
    return sorted(folder.rglob("*.xsd"))


def _pick_root_schema(folder: Path, xml_root_tag: str) -> Optional[Path]:
    xsds = _find_xsd_files(folder)
    if not xsds:
        return None

    tag_lower = xml_root_tag.lower()
    priorities: List[str] = []
    if "dps" in tag_lower:
        priorities = ["dps", "nfse"]
    elif "pedregevt" in tag_lower or "evento" in tag_lower:
        priorities = ["pedregevt", "evento", "dps"]
    else:
        priorities = ["nfse", "dps"]

    for kw in priorities:
        for x in xsds:
            name_l = x.name.lower()
            if name_l.startswith(kw) and "tipos" not in name_l:
                return x
        for x in xsds:
            if kw in x.name.lower() and "tipos" not in x.name.lower():
                return x

    for x in xsds:
        if "tipos" not in x.name.lower():
            return x
    return xsds[0]


def _compile_schema(xsd_path: Path) -> etree.XMLSchema:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    doc = etree.parse(str(xsd_path), parser)
    return etree.XMLSchema(doc)


def install_xsd_zip_bytes(version: str, zip_bytes: bytes, source_url: str = "upload-manual") -> Dict[str, Any]:
    version_clean = re.sub(r"[^a-zA-Z0-9._-]", "", version) or "custom"
    sha256 = hashlib.sha256(zip_bytes).hexdigest()

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        try:
            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                for member in zf.infolist():
                    # Proteção contra Zip Slip
                    target = (tmp_path / member.filename).resolve()
                    if not str(target).startswith(str(tmp_path.resolve())):
                        raise ValueError("Arquivo ZIP contém caminhos inválidos.")
                zf.extractall(tmp_path)
        except zipfile.BadZipFile as exc:
            raise ValueError(f"Arquivo baixado/enviado não é um ZIP válido: {exc}")

        xsds = _find_xsd_files(tmp_path)
        if not xsds:
            raise ValueError("Nenhum arquivo .xsd encontrado dentro do pacote ZIP.")

        # Testa compilação do XSD principal antes de promover
        tested_files = []
        for candidate_tag in ("NFSe", "DPS"):
            root_xsd = _pick_root_schema(tmp_path, candidate_tag)
            if root_xsd is not None:
                _compile_schema(root_xsd)
                tested_files.append(root_xsd.name)

        dest_dir = get_schemas_root() / version_clean
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

        # Copia preservando estrutura relativa a partir da pasta dos XSDs
        for xsd in xsds:
            rel = xsd.relative_to(tmp_path)
            out = dest_dir / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(xsd, out)

        saved_xsds = [str(x.relative_to(dest_dir)).replace("\\", "/") for x in _find_xsd_files(dest_dir)]

    manifest = load_manifest()
    manifest["versions"][version_clean] = {
        "version": version_clean,
        "sha256": sha256,
        "source_url": source_url,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "xsd_count": len(saved_xsds),
        "root_candidates": list(dict.fromkeys(tested_files)),
        "files": saved_xsds,
    }
    save_manifest(manifest)
    return manifest["versions"][version_clean]


async def check_and_update_schemas(portal_url: str, force: bool = False) -> Dict[str, Any]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) CalculadoraFiscalJundiai/0.4",
        "Accept": "text/html,application/xhtml+xml,application/zip,*/*",
    }
    manifest = load_manifest()
    found_packages: Dict[str, str] = {}

    async with httpx.AsyncClient(timeout=25.0, follow_redirects=True, headers=headers) as client:
        resp = await client.get(portal_url)
        resp.raise_for_status()

        ctype = (resp.headers.get("content-type") or "").lower()
        if "zip" in ctype or portal_url.lower().endswith(".zip"):
            m_ver = re.search(r"(v\d+\.\d+(?:\.\d+)?)", portal_url, re.IGNORECASE)
            ver = m_ver.group(1).lower() if m_ver else "custom"
            found_packages[ver] = portal_url
        else:
            extractor = _LinkExtractor()
            extractor.feed(resp.text)
            for href, text in extractor.links:
                if not href:
                    continue
                abs_url = urljoin(str(resp.url), href)
                combo = f"{text} {href}".lower()
                if "esquemas_xsd" in combo or ("xsd" in combo and (".zip" in combo or "download" in combo)):
                    m_ver = re.search(r"(v\d+\.\d+(?:\.\d+)?)", combo, re.IGNORECASE)
                    ver = m_ver.group(1).lower() if m_ver else "v1.02"
                    if ver not in found_packages:
                        found_packages[ver] = abs_url

        if not found_packages:
            raise ValueError(
                "Não foi possível localizar links de pacotes XSD automaticamente na página informada. "
                "Use a opção de URL direta do .zip ou envie o arquivo manualmente."
            )

        updated: List[str] = []
        unchanged: List[str] = []
        errors: Dict[str, str] = {}

        for ver, pkg_url in sorted(found_packages.items()):
            try:
                pkg_resp = await client.get(pkg_url)
                pkg_resp.raise_for_status()
                zip_bytes = pkg_resp.content
                new_hash = hashlib.sha256(zip_bytes).hexdigest()
                curr_hash = (manifest.get("versions", {}).get(ver) or {}).get("sha256")
                if not force and curr_hash == new_hash and (get_schemas_root() / ver).exists():
                    unchanged.append(ver)
                else:
                    install_xsd_zip_bytes(ver, zip_bytes, source_url=pkg_url)
                    updated.append(ver)
            except Exception as exc:
                errors[ver] = str(exc)

    manifest = load_manifest()
    manifest["last_check"] = datetime.now(timezone.utc).isoformat()
    save_manifest(manifest)

    return {
        "ok": len(errors) == 0,
        "portal_url": portal_url,
        "found": found_packages,
        "updated": updated,
        "unchanged": unchanged,
        "errors": errors,
        "manifest": manifest,
    }


def validate_xml_with_xsd(xml_bytes: bytes, version: str = "v1.02") -> Dict[str, Any]:
    ver_dir = get_schemas_root() / version
    if not ver_dir.exists() or not _find_xsd_files(ver_dir):
        return {
            "valid": False,
            "schema_installed": False,
            "version": version,
            "errors": [
                {
                    "line": 0,
                    "column": 0,
                    "message": f"Nenhum XSD instalado para a versão '{version}'. Vá em '6. Parametrização IA & Schemas' e baixe/envie os XSDs.",
                }
            ],
        }

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        xml_doc = etree.fromstring(xml_bytes, parser)
    except etree.XMLSyntaxError as exc:
        return {
            "valid": False,
            "schema_installed": True,
            "version": version,
            "errors": [{"line": exc.lineno or 0, "column": 0, "message": f"Erro de sintaxe XML: {exc.msg}"}],
        }

    root_tag = etree.QName(xml_doc).localname
    xsd_path = _pick_root_schema(ver_dir, root_tag)
    if xsd_path is None:
        return {
            "valid": False,
            "schema_installed": False,
            "version": version,
            "errors": [{"line": 0, "column": 0, "message": f"Nenhum arquivo .xsd compatível com <{root_tag}>."}],
        }

    schema = _compile_schema(xsd_path)
    is_valid = schema.validate(xml_doc)
    errs = [
        {"line": e.line, "column": e.column, "message": e.message}
        for e in schema.error_log
    ]
    return {
        "valid": bool(is_valid),
        "schema_installed": True,
        "version": version,
        "root_element": root_tag,
        "schema_file": xsd_path.name,
        "errors": errs,
    }


def build_xsd_tree_summary(version: str = "v1.02", root_element: str = "DPS", max_depth: int = 10) -> str:
    """Lê todos os .xsd da versão e monta uma árvore compacta com ordem exata, cardinalidade, atributos e enums."""
    ver_dir = get_schemas_root() / version
    if not ver_dir.exists():
        return f"Versão XSD '{version}' não instalada."

    XS = "{http://www.w3.org/2001/XMLSchema}"
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True)

    complex_types: Dict[str, etree._Element] = {}
    simple_types: Dict[str, etree._Element] = {}
    global_elements: Dict[str, etree._Element] = {}
    target_ns = ""

    for xsd_file in sorted(ver_dir.rglob("*.xsd")):
        try:
            doc = etree.parse(str(xsd_file), parser)
        except Exception:
            continue
        root = doc.getroot()
        if not target_ns and root.attrib.get("targetNamespace"):
            target_ns = root.attrib["targetNamespace"]
        for child in root:
            name = child.attrib.get("name")
            if not name:
                continue
            if child.tag == f"{XS}complexType":
                complex_types[name] = child
            elif child.tag == f"{XS}simpleType":
                simple_types[name] = child
            elif child.tag == f"{XS}element":
                global_elements[name] = child

    def strip_ns(t: str) -> str:
        return t.split(":", 1)[-1] if ":" in t else t

    def simple_hint(type_name: str, inline_st: Optional[etree._Element] = None) -> str:
        st = inline_st if inline_st is not None else simple_types.get(strip_ns(type_name))
        if st is None:
            return strip_ns(type_name) if type_name else ""
        restr = st.find(f"{XS}restriction")
        if restr is None:
            return strip_ns(type_name)
        enums = [e.attrib.get("value", "") for e in restr.findall(f"{XS}enumeration")]
        if enums:
            shown = ",".join(enums[:8]) + ("..." if len(enums) > 8 else "")
            return f"enum=[{shown}]"
        pat = restr.find(f"{XS}pattern")
        if pat is not None and pat.attrib.get("value"):
            return f"pattern={pat.attrib['value'][:45]}"
        min_l = restr.find(f"{XS}minLength")
        max_l = restr.find(f"{XS}maxLength")
        if min_l is not None or max_l is not None:
            return f"len({min_l.attrib.get('value','') if min_l is not None else ''}..{max_l.attrib.get('value','') if max_l is not None else ''})"
        return strip_ns(restr.attrib.get("base", type_name))

    lines: List[str] = [f"NAMESPACE: {target_ns or 'http://www.sped.fazenda.gov.br/nfse'} | VERSAO_XSD: {version}"]

    def walk_complex(ct_el: etree._Element, indent: int, depth: int, visited: set):
        pad = "  " * indent
        attrs = []
        for a in ct_el.findall(f".//{XS}attribute"):
            an = a.attrib.get("name", "")
            use = a.attrib.get("use", "optional")
            fixed = a.attrib.get("fixed", "")
            at = simple_hint(a.attrib.get("type", ""), a.find(f"{XS}simpleType"))
            extra = f"={fixed}" if fixed else (f"({at})" if at else "")
            attrs.append(f"@{an}{'[req]' if use=='required' else ''}{extra}")
        if attrs:
            lines.append(f"{pad}ATRIBUTOS: {' '.join(attrs)}")

        if depth >= max_depth:
            lines.append(f"{pad}...")
            return

        # Coleta sequência/choice diretos (incluindo complexContent/extension)
        containers = []
        for tag in (f"{XS}sequence", f"{XS}choice", f"{XS}all"):
            containers.extend(ct_el.findall(tag))
        cc = ct_el.find(f"{XS}complexContent")
        if cc is not None:
            ext = cc.find(f"{XS}extension")
            if ext is not None:
                base_t = strip_ns(ext.attrib.get("base", ""))
                if base_t in complex_types and base_t not in visited:
                    walk_complex(complex_types[base_t], indent, depth, visited | {base_t})
                for tag in (f"{XS}sequence", f"{XS}choice"):
                    containers.extend(ext.findall(tag))

        def walk_container(cont: etree._Element, is_choice: bool = False):
            for ch in cont:
                if ch.tag == f"{XS}sequence":
                    walk_container(ch, is_choice=False)
                elif ch.tag == f"{XS}choice":
                    lines.append(f"{pad}[ESCOLHA UM DE:]")
                    walk_container(ch, is_choice=True)
                elif ch.tag == f"{XS}element":
                    ename = ch.attrib.get("name") or strip_ns(ch.attrib.get("ref", ""))
                    if not ename:
                        continue
                    mino = ch.attrib.get("minOccurs", "1")
                    maxo = ch.attrib.get("maxOccurs", "1")
                    card = f"[{mino}..{'N' if maxo=='unbounded' else maxo}]"
                    tname = strip_ns(ch.attrib.get("type", ""))
                    inline_ct = ch.find(f"{XS}complexType")
                    inline_st = ch.find(f"{XS}simpleType")

                    if inline_ct is not None:
                        lines.append(f"{pad}{ename} {card}")
                        walk_complex(inline_ct, indent + 1, depth + 1, visited)
                    elif tname in complex_types:
                        lines.append(f"{pad}{ename} {card}")
                        if tname not in visited:
                            walk_complex(complex_types[tname], indent + 1, depth + 1, visited | {tname})
                    else:
                        hint = simple_hint(tname, inline_st)
                        lines.append(f"{pad}{ename} {card}" + (f" : {hint}" if hint else ""))

        for cont in containers:
            walk_container(cont, is_choice=(cont.tag == f"{XS}choice"))

    root_el = global_elements.get(root_element)
    if root_el is None:
        return f"Elemento raiz '{root_element}' não encontrado nos XSDs de {version}."

    lines.append(f"<{root_element}>")
    rt_name = strip_ns(root_el.attrib.get("type", ""))
    rt_ct = root_el.find(f"{XS}complexType") or complex_types.get(rt_name)
    if rt_ct is not None:
        walk_complex(rt_ct, 1, 1, {rt_name} if rt_name else set())

    return "\n".join(lines)
