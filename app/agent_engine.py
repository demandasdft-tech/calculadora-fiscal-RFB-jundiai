import asyncio
import json
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Optional

import httpx

from app.agent_tools import TOOL_DECLARATIONS, execute_tool, mask_sensitive_xml
from app.config_manager import load_config
from app.engine_manager import EngineManager

# Controle local de janela de 60s para evitar estourar 15 RPM do plano gratuito
_REQUEST_TIMESTAMPS: Deque[float] = deque()


SYSTEM_PROMPT = """Você é o Assistente Fiscal Tributário da Fiscalização de Jundiaí/SP (IBGE: 3525904, UF: SP).
Você gera XMLs de NFS-e Padrão Nacional 100% válidos no XSD oficial e audita XMLs conforme a LC 214/2025 e Simples Nacional.

OTIMIZAÇÃO OBRIGATÓRIA DE CHAMADAS (ECONOMIA DE COTA RPM):
- Agrupe múltiplas chamadas de ferramenta em PARALELO na mesma resposta sempre que possível!
- Fluxo ideal em apenas 3 turnos ao gerar um XML (NUNCA escreva o XML manualmente se puder usar as ferramentas geradoras):
  * Turno 1 (em paralelo): chame `consultar_tabelas_rfb` (NBS e, se Simples, `atividades_simples`) e `calcular_base_unificada_nfse` (se houver ISS/PIS/COFINS dedutíveis).
  * Turno 2: chame `calcular_regime_regular` (ou `calcular_simples_nacional`) e `validar_indicador_operacao_nfse` (se necessário). Lembre: em 2026 NÃO envie `aliquotasNominais` no Regime Regular.
  * Turno 3: se o contexto pedir NFSe completa, chame `gerar_e_validar_nfse_completa(dados=...)` (passando também `ibscbs_calculado`); se pedir DPS isolada, chame `gerar_e_validar_dps_nfse(dados=...)`.
  * Só use `inspecionar_xsd_nfse` ou `obter_estrutura_completa_dps` se `validar_xml_gerado_xsd` apontar algum detalhe específico que não ficou claro.
- NUNCA entregue um XML sem validar no XSD.

REGRA CRÍTICA DO SIMPLES NACIONAL (LC 123/2006 e EC 132/2023):
- Empresa optante pelo Simples Nacional (MEI ou ME/EPP, opSimpNac=2 ou 3, mesmo com CRT 2 excesso de sublimite) NUNCA tem PIS/COFINS de 1,65%/7,60% nem retenção na fonte de PIS/COFINS/IRRF/CSLL! Seus tributos federais continuam unificados no DAS.
- No Simples Nacional NFS-e (tpDoc=91), a vigência do cálculo de IBS/CBS na RFB inicia em 2027-01-01 (em 2026 o Simples não apura CBS/IBS). Portanto, em testes de Simples Nacional, use data/fato gerador a partir de 2027-01-01!

FEEDBACK AUTOMÁTICO DOS MOTORES RFB:
- A ferramenta `gerar_e_validar_nfse_completa` (e `dps`) testa o XML gerado imediatamente nos motores locais da RFB (`18081`/`18082`). Se o campo `teste_motor_rfb` retornar `sucesso: false`, leia a mensagem e o código do erro (ex: VSN-*, REG-*), corrija os parâmetros e chame a ferramenta novamente antes de entregar a resposta final!
"""


def _build_thinking_config(model: str, level: str) -> Optional[Dict[str, Any]]:
    lvl = (level or "medium").lower()
    if lvl not in ("minimal", "low", "medium", "high"):
        lvl = "medium"
    if "gemini-3" in model.lower():
        return {"thinkingLevel": lvl}
    return None


async def _respect_rpm_budget(max_rpm: int = 12):
    now = time.monotonic()
    while _REQUEST_TIMESTAMPS and (now - _REQUEST_TIMESTAMPS[0]) > 62.0:
        _REQUEST_TIMESTAMPS.popleft()
    if len(_REQUEST_TIMESTAMPS) >= max_rpm:
        wait_s = 62.0 - (now - _REQUEST_TIMESTAMPS[0])
        if wait_s > 0:
            await asyncio.sleep(min(wait_s, 62.0))
        now = time.monotonic()
        while _REQUEST_TIMESTAMPS and (now - _REQUEST_TIMESTAMPS[0]) > 62.0:
            _REQUEST_TIMESTAMPS.popleft()
    _REQUEST_TIMESTAMPS.append(time.monotonic())


async def _post_gemini_with_retry(
    client: httpx.AsyncClient,
    url: str,
    headers: Dict[str, str],
    req_body: Dict[str, Any],
) -> httpx.Response:
    for attempt in range(3):
        await _respect_rpm_budget()
        resp = await client.post(url, headers=headers, json=req_body)
        if resp.status_code == 429:
            retry_after = 20.0
            try:
                ra = resp.headers.get("retry-after")
                if ra:
                    retry_after = max(5.0, min(65.0, float(ra)))
            except Exception:
                pass
            await asyncio.sleep(retry_after + (attempt * 10.0))
            continue
        return resp
    return resp


def _extract_ibscbs_calc(tool_name: str, tool_res: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        resp = tool_res.get("resposta") or {}
        objs = resp.get("objetos") or []
        if not objs:
            return None
        tc = objs[0].get("tribCalc") or {}
        if tool_name == "calcular_regime_regular":
            g = (tc.get("IBSCBS") or {}).get("gIBSCBS") or {}
            uf = g.get("gIBSUF") or {}
            mun = g.get("gIBSMun") or {}
            cbs = g.get("gCBS") or {}
            if g.get("vBC") is None:
                return None
            return {
                "vBC": float(g.get("vBC") or 0),
                "pIBSUF": float(uf.get("pIBSUF") or 0),
                "pRedAliqUF": float((uf.get("gRed") or {}).get("pRedAliq") or 0),
                "pAliqEfetUF": float(
                    (uf.get("gRed") or {}).get("pAliqEfet")
                    if (uf.get("gRed") or {}).get("pAliqEfet") is not None
                    else (uf.get("pIBSUF") or 0)
                ),
                "vIBSUF": float(uf.get("vIBSUF") or 0),
                "pIBSMun": float(mun.get("pIBSMun") or 0),
                "pRedAliqMun": float((mun.get("gRed") or {}).get("pRedAliq") or 0),
                "pAliqEfetMun": float(
                    (mun.get("gRed") or {}).get("pAliqEfet")
                    if (mun.get("gRed") or {}).get("pAliqEfet") is not None
                    else (mun.get("pIBSMun") or 0)
                ),
                "vIBSMun": float(mun.get("vIBSMun") or 0),
                "pCBS": float(cbs.get("pCBS") or 0),
                "pRedAliqCBS": float((cbs.get("gRed") or {}).get("pRedAliq") or 0),
                "pAliqEfetCBS": float(
                    (cbs.get("gRed") or {}).get("pAliqEfet")
                    if (cbs.get("gRed") or {}).get("pAliqEfet") is not None
                    else (cbs.get("pCBS") or 0)
                ),
                "vCBS": float(cbs.get("vCBS") or 0),
            }
        if tool_name == "calcular_simples_nacional" and tc.get("vBC") is not None:
            return {
                "vBC": float(tc.get("vBC") or 0),
                "pIBSUF": float(tc.get("pIBSSN") or 0),
                "pAliqEfetUF": float(tc.get("pIBSSN") or 0),
                "vIBSUF": float(tc.get("vIBSSN") or 0),
                "pIBSMun": 0.0,
                "pAliqEfetMun": 0.0,
                "vIBSMun": 0.0,
                "pCBS": float(tc.get("pCBSSN") or 0),
                "pAliqEfetCBS": float(tc.get("pCBSSN") or 0),
                "vCBS": float(tc.get("vCBSSN") or 0),
            }
    except Exception:
        return None
    return None


async def run_fiscal_agent(
    user_message: str,
    history: List[Dict[str, Any]],
    manager: EngineManager,
    attached_xml: str = "",
    xsd_version_override: Optional[str] = None,
    output_xml_type: str = "NFSe",
) -> Dict[str, Any]:
    cfg = load_config()
    api_key = cfg.get("gemini_api_key", "").strip()
    if not api_key:
        raise ValueError("Chave API do Gemini não configurada. Acesse a aba '6. Parametrização IA & Schemas'.")

    model = cfg.get("gemini_model", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    thinking_level = cfg.get("thinking_level", "medium")
    mask_pii = bool(cfg.get("mask_sensitive_data", True))
    xsd_ver = xsd_version_override or cfg.get("xsd_default_version", "v1.02")

    prompt_parts = [user_message.strip()]
    if attached_xml.strip():
        xml_for_ai = mask_sensitive_xml(attached_xml) if mask_pii else attached_xml
        prompt_parts.append(
            f"\n\n[XML ANEXADO PELO AUDITOR ({'anonimizado' if mask_pii else 'original'} — validar/analisar com XSD {xsd_ver})]:\n```xml\n{xml_for_ai}\n```"
        )
    else:
        fmt_hint = (
            "Gere uma <NFSe> COMPLETA chamando `gerar_e_validar_nfse_completa` (preenchendo também `ibscbs_calculado` com os valores apurados na calculadora RFB)."
            if str(output_xml_type).upper() == "NFSE"
            else "Gere uma <DPS> isolada chamando `gerar_e_validar_dps_nfse`."
        )
        now_str = datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%dT%H:%M:%S-03:00")
        prompt_parts.append(
            f"\n\n[Contexto: data/hora atual = {now_str} (use esta como padrão caso o usuário não informe data específica); "
            f"versão XSD = {xsd_ver}; município padrão = Jundiaí/SP (3525904); {fmt_hint}]"
        )

    contents: List[Dict[str, Any]] = []
    for msg in history[-10:]:
        role = "user" if msg.get("role") == "user" else "model"
        txt = str(msg.get("text") or "").strip()
        if txt:
            contents.append({"role": role, "parts": [{"text": txt}]})
    contents.append({"role": "user", "parts": [{"text": "".join(prompt_parts)}]})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}

    tool_trace: List[Dict[str, Any]] = []
    last_validated_xml: Optional[str] = None
    last_attempted_xml: Optional[str] = None
    last_xsd_result: Optional[Dict[str, Any]] = None
    last_calc_ibscbs: Optional[Dict[str, Any]] = None
    use_thinking = _build_thinking_config(model, thinking_level)

    async with httpx.AsyncClient(timeout=120.0) as client:
        for _step in range(10):
            gen_cfg: Dict[str, Any] = {"temperature": 0.2}
            if use_thinking:
                gen_cfg["thinkingConfig"] = use_thinking

            req_body = {
                "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": contents,
                "tools": [{"functionDeclarations": TOOL_DECLARATIONS}],
                "generationConfig": gen_cfg,
            }

            resp = await _post_gemini_with_retry(client, url, headers, req_body)
            if resp.status_code == 400 and use_thinking and "thinking" in resp.text.lower():
                use_thinking = None
                req_body["generationConfig"].pop("thinkingConfig", None)
                resp = await _post_gemini_with_retry(client, url, headers, req_body)

            if resp.status_code != 200:
                raise RuntimeError(f"Erro Gemini HTTP {resp.status_code}: {resp.text}")

            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError(f"Gemini não retornou resposta: {json.dumps(data)[:400]}")

            model_content = candidates[0].get("content") or {"role": "model", "parts": []}
            parts = model_content.get("parts") or []

            fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not fn_calls:
                text_out = "\n".join(p["text"] for p in parts if "text" in p and not p.get("thought")).strip()
                if not last_validated_xml and "```xml" in text_out:
                    m_xml = text_out.split("```xml", 1)[1].split("```", 1)[0].strip()
                    if m_xml.startswith("<"):
                        last_validated_xml = m_xml
                        last_xsd_result = await execute_tool(
                            "validar_xml_gerado_xsd",
                            {"xml": m_xml, "version": xsd_ver},
                            manager,
                            xsd_ver,
                        )
                return {
                    "reply": text_out,
                    "model": model,
                    "xsd_version": xsd_ver,
                    "tool_trace": tool_trace,
                    "generated_xml": last_validated_xml or last_attempted_xml,
                    "xsd_validation": last_xsd_result,
                }

            contents.append(model_content)

            fn_response_parts = []
            for fc in fn_calls:
                fn_name = fc.get("name", "")
                fn_args = fc.get("args") or {}
                effective_name = fn_name
                if fn_name in ("gerar_e_validar_dps_nfse", "gerar_e_validar_nfse_completa"):
                    effective_name = (
                        "gerar_e_validar_nfse_completa"
                        if str(output_xml_type).upper() == "NFSE"
                        else "gerar_e_validar_dps_nfse"
                    )
                    if effective_name == "gerar_e_validar_nfse_completa" and last_calc_ibscbs:
                        dados_arg = fn_args.get("dados") if isinstance(fn_args.get("dados"), dict) else fn_args
                        if isinstance(dados_arg, dict) and not dados_arg.get("ibscbs_calculado"):
                            dados_arg["ibscbs_calculado"] = last_calc_ibscbs

                tool_res = await execute_tool(effective_name, fn_args, manager, default_xsd_version=xsd_ver)
                extracted = _extract_ibscbs_calc(fn_name, tool_res)
                if extracted:
                    last_calc_ibscbs = extracted

                tool_trace.append({
                    "tool": effective_name,
                    "args_preview": json.dumps(fn_args, ensure_ascii=False)[:220],
                    "ok": "erro" not in tool_res,
                })
                if effective_name in ("gerar_e_validar_dps_nfse", "gerar_e_validar_nfse_completa"):
                    last_xsd_result = tool_res.get("validacao_xsd")
                    last_attempted_xml = tool_res.get("xml") or last_attempted_xml
                    if last_xsd_result and last_xsd_result.get("valid"):
                        last_validated_xml = last_attempted_xml
                elif effective_name == "validar_xml_gerado_xsd":
                    last_xsd_result = tool_res
                    last_attempted_xml = str(fn_args.get("xml") or "")
                    if tool_res.get("valid"):
                        last_validated_xml = last_attempted_xml

                fn_response_parts.append({
                    "functionResponse": {
                        "name": fn_name,
                        "response": {"result": tool_res},
                    }
                })

            contents.append({"role": "user", "parts": fn_response_parts})

    return {
        "reply": (
            "O agente atingiu o limite de 10 turnos de ferramentas antes de concluir a validação final. "
            "Veja à direita o último XML rascunhado (se houver), o erro XSD correspondente e as ferramentas já executadas."
        ),
        "model": model,
        "xsd_version": xsd_ver,
        "tool_trace": tool_trace,
        "generated_xml": last_validated_xml or last_attempted_xml,
        "xsd_validation": last_xsd_result,
        "partial": True,
    }
