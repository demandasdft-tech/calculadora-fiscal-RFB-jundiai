import json
from pathlib import Path
from typing import Any, Dict

from app.engine_manager import get_runtime_root

DEFAULT_XSD_PORTAL = "https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual"

DEFAULT_PROMPT_SIMPLES = "Gere um XML de DPS da NFS-e válido no XSD v1.02 para uma empresa prestadora de Jundiaí/SP (IBGE 3525904) optante pelo Simples Nacional (ME/EPP) com excesso de sublimite (CRT 2 — tributos federais pelo Simples e ISSQN recolhido fora do Simples pela guia municipal de Jundiaí, sem retenção; IBS/CBS conforme regra vigente), serviço de transporte municipal de passageiros, valor R$ 1.000,00, alíquota ISSQN 2%, prestador CNPJ 44555666000177 e tomador CNPJ 98765432000100. Consulte NBS, cClassTrib e atividade no SQLite, calcule nos motores da RFB e gere/valide o XML completo usando gerar_e_validar_dps_nfse."

DEFAULT_PROMPT_REGIME = "Gere um XML de DPS da NFS-e válido no XSD v1.02 para empresa do Regime Regular (Lucro Real) em Jundiaí/SP (IBGE 3525904), serviço de consultoria em TI, valor R$ 2.500,00, ISSQN 2% (sem retenção), prestador CNPJ 44555666000177 e tomador CNPJ 11222333000181. Inclua corretamente os tributos federais do Lucro Real (PIS 1,65% e COFINS 7,60% CST 01, além das retenções na fonte aplicáveis a consultoria PJ: IRRF 1,5%, CSLL 1,0% e PIS/COFINS retidos se cabível), calcule a Base Unificada NFS-e e o IBS/CBS nos motores da RFB e gere/valide o XML completo usando gerar_e_validar_dps_nfse."

DEFAULT_CONFIG: Dict[str, Any] = {
    "gemini_api_key": "",
    "gemini_model": "gemini-3.5-flash-lite",
    "thinking_level": "medium",
    "mask_sensitive_data": True,
    "xsd_default_version": "v1.02",
    "xsd_auto_check": True,
    "xsd_source_url": DEFAULT_XSD_PORTAL,
    "prompt_template_simples": DEFAULT_PROMPT_SIMPLES,
    "prompt_template_regime": DEFAULT_PROMPT_REGIME,
}


def get_config_path() -> Path:
    return get_runtime_root() / "config_ia.json"


def load_config() -> Dict[str, Any]:
    path = get_config_path()
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    return cfg


def save_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_config()
    for key in DEFAULT_CONFIG:
        if key in updates:
            if key == "gemini_api_key":
                val = str(updates[key] or "").strip()
                if val and "..." not in val:
                    cfg[key] = val
            elif key in ("mask_sensitive_data", "xsd_auto_check"):
                cfg[key] = bool(updates[key])
            else:
                cfg[key] = str(updates[key] or DEFAULT_CONFIG[key]).strip()

    if updates.get("clear_api_key"):
        cfg["gemini_api_key"] = ""

    path = get_config_path()
    path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg


def mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 10:
        return "*" * len(k)
    return f"{k[:6]}...{k[-4:]}"


def get_public_config() -> Dict[str, Any]:
    cfg = load_config()
    raw_key = cfg.get("gemini_api_key", "")
    return {
        "has_api_key": bool(raw_key),
        "api_key_masked": mask_api_key(raw_key),
        "gemini_model": cfg.get("gemini_model", "gemini-3.5-flash-lite"),
        "thinking_level": cfg.get("thinking_level", "medium"),
        "mask_sensitive_data": bool(cfg.get("mask_sensitive_data", True)),
        "xsd_default_version": cfg.get("xsd_default_version", "v1.02"),
        "xsd_auto_check": bool(cfg.get("xsd_auto_check", True)),
        "xsd_source_url": cfg.get("xsd_source_url", DEFAULT_XSD_PORTAL),
        "prompt_template_simples": cfg.get("prompt_template_simples", DEFAULT_PROMPT_SIMPLES),
        "prompt_template_regime": cfg.get("prompt_template_regime", DEFAULT_PROMPT_REGIME),
        "default_prompt_simples": DEFAULT_PROMPT_SIMPLES,
        "default_prompt_regime": DEFAULT_PROMPT_REGIME,
    }
