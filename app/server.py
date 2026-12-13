import threading
import time
from typing import Callable, Optional

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response, JSONResponse
import httpx

from app.engine_manager import EngineManager
from app.xml_importer import parse_fiscal_xml
from app.config_manager import get_public_config, load_config, save_config
from app.agent_engine import run_fiscal_agent
from app.schema_manager import (
    check_and_update_schemas,
    install_xsd_zip_bytes,
    load_manifest,
    validate_xml_with_xsd,
)

manager = EngineManager()
app = FastAPI(title="Calculadora Fiscal RFB - Jundiaí (Hub Local)", version="0.4.0")

_shutdown_hook: Optional[Callable[[], None]] = None


def register_shutdown_hook(fn: Callable[[], None]):
    global _shutdown_hook
    _shutdown_hook = fn


@app.get("/", response_class=HTMLResponse)
async def index():
    html_path = manager.bundle_dir / "app" / "templates" / "index.html"
    if not html_path.exists():
        html_path = manager.runtime_root / "app" / "templates" / "index.html"
    if not html_path.exists():
        return HTMLResponse("<h1>index.html não encontrado</h1>", status_code=500)
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/status")
async def api_status():
    return await manager.get_status()


@app.get("/api/version-check")
async def api_version_check():
    """Consulta /api/versao/status das calculadoras locais para saber se a RFB publicou base nova."""
    urls = [
        f"http://127.0.0.1:{manager.ports['regime_regular']}/api/versao/status",
        f"http://127.0.0.1:{manager.ports['simples_nacional']}/api/versao/status",
    ]
    async with httpx.AsyncClient(timeout=6.0) as client:
        for url in urls:
            try:
                resp = await client.get(url)
                if resp.status_code == 200:
                    d = resp.json()
                    online = d.get("versaoDbRemota") is not None
                    outdated = online and (not d.get("dbAtualizada", True) or not d.get("aplicacaoAtualizada", True))
                    return {
                        "checked": True,
                        "online": online,
                        "outdated": outdated,
                        "local_app": d.get("versaoAplicacaoLocal"),
                        "remote_app": d.get("versaoAplicacaoRemota"),
                        "local_db": d.get("versaoDbLocal"),
                        "remote_db": d.get("versaoDbRemota"),
                        "local_db_date": d.get("dataDbLocal"),
                        "remote_db_date": d.get("dataDbRemota"),
                    }
            except Exception:
                continue
    return {"checked": False, "online": False, "outdated": False}


@app.post("/api/engines/restart")
async def api_restart():
    manager.restart_all()
    return {"ok": True, "message": "Motores reiniciados."}


@app.post("/api/shutdown")
async def api_shutdown():
    def _do_shutdown():
        time.sleep(0.25)
        manager.stop_all()
        if _shutdown_hook is not None:
            _shutdown_hook()

    threading.Thread(target=_do_shutdown, daemon=True).start()
    return {"ok": True, "message": "Encerrando Hub e motores da RFB."}


@app.get("/api/logs/{engine}")
async def api_logs(engine: str):
    return {"engine": engine, "log": manager.read_log(engine)}


# ================= PARAMETRIZAÇÃO IA (GEMINI) =================
@app.get("/api/config")
async def api_get_config():
    return get_public_config()


@app.post("/api/config")
async def api_save_config(request: Request):
    data = await request.json()
    save_config(data if isinstance(data, dict) else {})
    return get_public_config()


@app.post("/api/ia/models")
async def api_ia_models(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    cfg = load_config()
    req_key = str((body or {}).get("api_key") or "").strip()
    api_key = req_key if (req_key and "..." not in req_key) else cfg.get("gemini_api_key", "")
    if not api_key:
        return JSONResponse({"erro": "Informe ou salve uma Chave API do Gemini primeiro."}, status_code=400)

    url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers={"x-goog-api-key": api_key})
        if resp.status_code != 200:
            return JSONResponse({"erro": f"Google API retornou HTTP {resp.status_code}: {resp.text}"}, status_code=resp.status_code)
        raw_models = resp.json().get("models", [])
        models = []
        for m in raw_models:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            name = (m.get("name") or "").replace("models/", "")
            if "gemini" not in name.lower():
                continue
            models.append({
                "id": name,
                "displayName": m.get("displayName") or name,
                "description": (m.get("description") or "")[:160],
                "thinking": bool(m.get("thinking", False)),
            })
        models.sort(key=lambda x: x["id"], reverse=True)
        return {"models": models}
    except Exception as exc:
        return JSONResponse({"erro": f"Falha ao consultar modelos do Gemini: {exc}"}, status_code=502)


@app.post("/api/ia/test-connection")
async def api_ia_test(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    cfg = load_config()
    req_key = str((body or {}).get("api_key") or "").strip()
    api_key = req_key if (req_key and "..." not in req_key) else cfg.get("gemini_api_key", "")
    model = str((body or {}).get("model") or cfg.get("gemini_model") or "gemini-3.5-flash-lite").strip()

    if not api_key:
        return JSONResponse({"erro": "Informe ou salve uma Chave API do Gemini."}, status_code=400)

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": "Responda apenas: Conexao Gemini OK."}]}],
        "generationConfig": {"maxOutputTokens": 30},
    }
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, headers={"x-goog-api-key": api_key, "Content-Type": "application/json"}, json=payload)
        if resp.status_code != 200:
            return JSONResponse({"erro": f"Erro HTTP {resp.status_code} ({model}): {resp.text}"}, status_code=resp.status_code)
        data = resp.json()
        text = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0].get("text", "")
        return {"ok": True, "model": model, "reply": text.strip()}
    except Exception as exc:
        return JSONResponse({"erro": f"Falha de conexão com Gemini: {exc}"}, status_code=502)


@app.post("/api/ia/chat")
async def api_ia_chat(request: Request):
    try:
        ctype = (request.headers.get("content-type") or "").lower()
        attached_xml = ""
        history = []
        xsd_version = None
        output_xml_type = "NFSe"
        if "multipart/form-data" in ctype:
            form = await request.form()
            message = str(form.get("message") or "").strip()
            xsd_version = str(form.get("xsd_version") or "").strip() or None
            output_xml_type = str(form.get("output_xml_type") or "NFSe").strip()
            hist_raw = str(form.get("history") or "[]")
            import json as _json
            try:
                history = _json.loads(hist_raw)
            except Exception:
                history = []
            up = form.get("xml_file")
            if up is not None and hasattr(up, "read"):
                raw = await up.read()
                if raw:
                    attached_xml = raw.decode("utf-8", errors="replace")
            elif form.get("xml_text"):
                attached_xml = str(form.get("xml_text"))
        else:
            body = await request.json()
            message = str(body.get("message") or "").strip()
            history = body.get("history") or []
            attached_xml = str(body.get("xml") or "")
            xsd_version = body.get("xsd_version") or None
            output_xml_type = str(body.get("output_xml_type") or "NFSe").strip()

        if not message:
            return JSONResponse({"erro": "Digite uma instrução ou pergunta para o Assistente Fiscal."}, status_code=400)

        result = await run_fiscal_agent(
            user_message=message,
            history=history,
            manager=manager,
            attached_xml=attached_xml,
            xsd_version_override=xsd_version,
            output_xml_type=output_xml_type,
        )
        return JSONResponse(result)
    except ValueError as exc:
        return JSONResponse({"erro": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"erro": str(exc)}, status_code=500)


# ================= SCHEMAS XSD NFS-E =================
@app.get("/api/schemas/status")
async def api_schemas_status():
    return load_manifest()


@app.post("/api/schemas/check-update")
async def api_schemas_check_update(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    cfg = load_config()
    portal_url = str((body or {}).get("url") or cfg.get("xsd_source_url") or "").strip()
    force = bool((body or {}).get("force", False))
    try:
        result = await check_and_update_schemas(portal_url, force=force)
        return result
    except Exception as exc:
        return JSONResponse({"erro": str(exc)}, status_code=400)


@app.post("/api/schemas/upload")
async def api_schemas_upload(request: Request):
    form = await request.form()
    version = str(form.get("version") or "v1.02").strip()
    up = form.get("zip_file")
    if up is None or not hasattr(up, "read"):
        return JSONResponse({"erro": "Envie um arquivo .zip contendo os .xsd."}, status_code=400)
    raw = await up.read()
    try:
        info = install_xsd_zip_bytes(version, raw, source_url=f"upload:{getattr(up, 'filename', 'schema.zip')}")
        return {"ok": True, "installed": info}
    except Exception as exc:
        return JSONResponse({"erro": str(exc)}, status_code=400)


@app.post("/api/schemas/validate")
async def api_schemas_validate(request: Request):
    cfg = load_config()
    version = request.query_params.get("version") or cfg.get("xsd_default_version", "v1.02")
    raw_bytes = await _extract_xml_bytes(request)
    if not raw_bytes.strip():
        return JSONResponse({"erro": "Envie um XML para validar contra o XSD."}, status_code=400)
    return validate_xml_with_xsd(raw_bytes, version=version)


# ================= PARSER XML & PROXIES RFB =================
async def _extract_xml_bytes(request: Request) -> bytes:
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        data = await request.json()
        xml_str = data.get("xml") or data.get("xml_text") or ""
        return str(xml_str).encode("utf-8") if str(xml_str).strip() else b""
    if "multipart/form-data" in ctype or "application/x-www-form-urlencoded" in ctype:
        form = await request.form()
        up = form.get("xml_file")
        if up is not None and hasattr(up, "read"):
            content = await up.read()
            if content:
                return content
        txt = form.get("xml_text") or form.get("xml") or ""
        return str(txt).encode("utf-8") if str(txt).strip() else b""
    return await request.body()


@app.post("/api/parse-xml")
async def api_parse_xml(request: Request):
    try:
        raw_bytes = await _extract_xml_bytes(request)
        if not raw_bytes.strip():
            return JSONResponse(
                {"erro": "Envie XML em JSON ({'xml': '...'}), multipart (xml_file/xml_text) ou application/xml."},
                status_code=400,
            )
        parsed = parse_fiscal_xml(raw_bytes)
        return JSONResponse(parsed)
    except Exception as exc:
        return JSONResponse({"erro": f"Não foi possível ler o XML: {exc}"}, status_code=400)


@app.post("/api/proxy/danfse")
async def proxy_danfse(request: Request):
    ctype = (request.headers.get("content-type") or "").lower()
    stc_val = request.query_params.get("stc", "0")
    canhoto_val = request.query_params.get("canhoto", "true")

    if "multipart/form-data" in ctype or "application/x-www-form-urlencoded" in ctype:
        form = await request.form()
        if "stc" in form and "stc" not in request.query_params:
            stc_val = str(form.get("stc"))
        if "canhoto" in form and "canhoto" not in request.query_params:
            canhoto_val = str(form.get("canhoto"))
        up = form.get("xml_file")
        if up is not None and hasattr(up, "read"):
            raw_bytes = await up.read()
        else:
            raw_bytes = str(form.get("xml_text") or form.get("xml") or "").encode("utf-8")
    elif "application/json" in ctype:
        data = await request.json()
        raw_bytes = str(data.get("xml") or data.get("xml_text") or "").encode("utf-8")
    else:
        raw_bytes = await request.body()

    if not raw_bytes.strip():
        return JSONResponse({"erro": "Envie o XML no corpo (application/xml), JSON ou upload."}, status_code=400)

    target = f"http://127.0.0.1:{manager.ports['danfse']}/api/danfse"
    params = {
        "stc": str(stc_val),
        "canhoto": str(canhoto_val).lower(),
    }
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                target,
                params=params,
                content=raw_bytes,
                headers={"Content-Type": "application/xml"},
            )
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/octet-stream"),
        )
    except Exception as exc:
        return JSONResponse(
            {"erro": f"Falha ao comunicar com o Gerador DANFSe: {exc}"},
            status_code=502,
        )


async def _forward_request(base_url: str, path: str, request: Request) -> Response:
    url = f"{base_url}/{path.lstrip('/')}"
    body = await request.body()
    headers = {}
    if "content-type" in request.headers:
        headers["Content-Type"] = request.headers["content-type"]
    if "accept" in request.headers:
        headers["Accept"] = request.headers["accept"]

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.request(
                method=request.method,
                url=url,
                params=list(request.query_params.multi_items()),
                content=body if body else None,
                headers=headers,
            )
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "application/json"),
        )
    except Exception as exc:
        return JSONResponse(
            {"erro": f"Motor indisponível ou ainda inicializando: {exc}"},
            status_code=502,
        )


@app.api_route("/api/proxy/regime-regular/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy_regime_regular(path: str, request: Request):
    base = f"http://127.0.0.1:{manager.ports['regime_regular']}/api/calculadora"
    return await _forward_request(base, path, request)


@app.api_route("/api/proxy/simples/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy_simples(path: str, request: Request):
    base = f"http://127.0.0.1:{manager.ports['simples_nacional']}/api"
    return await _forward_request(base, path, request)
