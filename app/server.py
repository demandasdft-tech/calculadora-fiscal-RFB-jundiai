from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.responses import HTMLResponse, Response, JSONResponse
import httpx

from app.engine_manager import EngineManager
from app.xml_importer import parse_fiscal_xml

manager = EngineManager()
app = FastAPI(title="Calculadora Fiscal RFB - Jundiaí", version="0.2.0")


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


@app.post("/api/engines/restart")
async def api_restart():
    manager.restart_all()
    return {"ok": True, "message": "Motores reiniciados."}


@app.get("/api/logs/{engine}")
async def api_logs(engine: str):
    return {"engine": engine, "log": manager.read_log(engine)}


@app.post("/api/parse-xml")
async def api_parse_xml(
    xml_text: str = Form(""),
    xml_file: UploadFile | None = File(default=None),
):
    try:
        if xml_file is not None and xml_file.filename:
            raw_bytes = await xml_file.read()
        elif xml_text.strip():
            raw_bytes = xml_text.encode("utf-8")
        else:
            return JSONResponse({"erro": "Selecione um arquivo XML para importar."}, status_code=400)
        parsed = parse_fiscal_xml(raw_bytes)
        return JSONResponse(parsed)
    except Exception as exc:
        return JSONResponse({"erro": f"Não foi possível ler o XML: {exc}"}, status_code=400)


@app.post("/api/proxy/danfse")
async def proxy_danfse(
    stc: int = Form(0),
    canhoto: bool = Form(True),
    xml_text: str = Form(""),
    xml_file: UploadFile | None = File(default=None),
):
    if xml_file is not None and xml_file.filename:
        raw_bytes = await xml_file.read()
    elif xml_text.strip():
        raw_bytes = xml_text.encode("utf-8")
    else:
        return JSONResponse({"erro": "Envie um arquivo XML ou cole o conteúdo XML."}, status_code=400)

    target = f"http://127.0.0.1:{manager.ports['danfse']}/api/danfse"
    params = {"stc": stc, "canhoto": str(canhoto).lower()}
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
                params=dict(request.query_params),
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


@app.api_route("/api/proxy/regime-regular/{path:path}", methods=["GET", "POST"])
async def proxy_regime_regular(path: str, request: Request):
    base = f"http://127.0.0.1:{manager.ports['regime_regular']}/api/calculadora"
    return await _forward_request(base, path, request)


@app.api_route("/api/proxy/simples/{path:path}", methods=["GET", "POST"])
async def proxy_simples(path: str, request: Request):
    base = f"http://127.0.0.1:{manager.ports['simples_nacional']}/api"
    return await _forward_request(base, path, request)
