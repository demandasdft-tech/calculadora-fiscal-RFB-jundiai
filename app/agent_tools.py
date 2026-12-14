import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from xml.dom import minidom

import httpx

from app.engine_manager import EngineManager
from app.schema_manager import build_xsd_tree_summary, get_schemas_root, validate_xml_with_xsd
from app.xml_importer import parse_fiscal_xml


def _now_brt_iso() -> str:
    return datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%dT%H:%M:%S-03:00")


def _today_brt() -> str:
    return datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%d")


def mask_sensitive_xml(xml_text: str) -> str:
    masked = re.sub(r"(<CNPJ>)\s*\d{14}\s*(</CNPJ>)", r"\1 00000000000191 \2", xml_text)
    masked = re.sub(r"(<CPF>)\s*\d{11}\s*(</CPF>)", r"\1 00000000000 \2", masked)
    masked = re.sub(r"(<xNome>)(.*?)(</xNome>)", r"\1CONTRIBUINTE_ANONIMIZADO\3", masked, flags=re.DOTALL)
    masked = re.sub(r"(<xFant>)(.*?)(</xFant>)", r"\1FANTASIA_ANONIMIZADA\3", masked, flags=re.DOTALL)
    masked = re.sub(r"(<email>)(.*?)(</email>)", r"\1anonimo@exemplo.invalid\3", masked, flags=re.DOTALL)
    masked = re.sub(r"(<fone>)(.*?)(</fone>)", r"\1 1100000000 \2", masked, flags=re.DOTALL)
    return masked


def _compact_item(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    out = {}
    for k, v in item.items():
        if isinstance(v, str) and len(v) > 220:
            out[k] = v[:220] + "..."
        elif isinstance(v, list) and len(v) > 8:
            out[k] = v[:8]
        else:
            out[k] = v
    return out


def _only_digits(val: Any) -> str:
    return re.sub(r"\D", "", str(val or ""))


def _fmt_dec(val: Any) -> str:
    try:
        num = float(val or 0.0)
    except Exception:
        num = 0.0
    return f"{num:.2f}"


def _clean_flag01(val: Any, default: str = "0") -> str:
    s = str(val if val is not None else default).strip().lower()
    if s in ("1", "true", "sim", "s"):
        return "1"
    if s in ("0", "false", "nao", "não", "n"):
        return "0"
    return default


def _clean_code(val: Any, default: str = "") -> str:
    return re.sub(r"\s+", "", str(val if val is not None else default))


def _normalize_dh_tz(val: Any, default: str | None = None) -> str:
    fallback = default or _now_brt_iso()
    s = str(val or "").strip()
    if not s:
        return fallback
    s = re.sub(r"\.\d+", "", s)
    if s.endswith("Z"):
        s = s[:-1] + "-03:00"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return f"{s}T10:00:00-03:00"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", s):
        return f"{s.replace(' ', 'T')}:00-03:00"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", s):
        return f"{s.replace(' ', 'T')}-03:00"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}", s):
        return s
    return fallback


def _sub(parent: ET.Element, tag: str, text: Any = None) -> ET.Element:
    el = ET.SubElement(parent, tag)
    if text is not None:
        el.text = str(text)
    return el


def _build_dps_element(dados: Dict[str, Any], with_xmlns: bool = True) -> ET.Element:
    ns = "http://www.sped.fazenda.gov.br/nfse"
    ident = dados.get("identificacao") or {}
    prest = dados.get("prestador") or {}
    toma = dados.get("tomador") or {}
    serv = dados.get("servico") or {}
    val = dados.get("valores") or {}
    ibscbs_in = dados.get("ibscbs") or {}

    c_loc_emi = _only_digits(ident.get("cLocEmi") or prest.get("cMun") or "3525904").zfill(7)[:7]
    doc_prest = _only_digits(prest.get("cnpj_cpf") or prest.get("CNPJ") or prest.get("CPF") or "44555666000177")
    is_cpf_prest = len(doc_prest) <= 11
    tp_insc_id = "1" if is_cpf_prest else "2"
    doc_padded = doc_prest.zfill(14)[:14]
    serie_num = _only_digits(ident.get("serie") or "1").zfill(5)[:5]
    n_dps_raw = str(int(_only_digits(ident.get("nDPS") or "1") or "1"))
    n_dps_pad = n_dps_raw.zfill(15)[:15]
    inf_id = f"DPS{c_loc_emi}{tp_insc_id}{doc_padded}{serie_num}{n_dps_pad}"

    raw_dh = ident.get("dhEmi")
    # Para o ADN não rejeitar com E0008, dhEmi padrão é o momento atual
    dh_emi = _normalize_dh_tz(raw_dh) if raw_dh and str(raw_dh)[:4] <= "2026" else _now_brt_iso()
    d_compet = str(ident.get("dCompet") or dh_emi[:10]).strip()

    attrs = {"versao": "1.02"}
    if with_xmlns:
        attrs["xmlns"] = ns
    root = ET.Element("DPS", attrs)
    inf = _sub(root, "infDPS")
    inf.set("Id", inf_id)

    _sub(inf, "tpAmb", str(ident.get("tpAmb") or "2"))
    _sub(inf, "dhEmi", dh_emi)
    _sub(inf, "verAplic", str(ident.get("verAplic") or "CalcRFB_1.0")[:20])
    _sub(inf, "serie", str(int(serie_num)))
    _sub(inf, "nDPS", n_dps_raw)
    _sub(inf, "dCompet", d_compet)
    _sub(inf, "tpEmit", str(ident.get("tpEmit") or "1"))
    _sub(inf, "finNFSe", "0")
    _sub(inf, "cLocEmi", c_loc_emi)

    # Prestador
    p_el = _sub(inf, "prest")
    if is_cpf_prest:
        _sub(p_el, "CPF", doc_prest.zfill(11)[:11])
    else:
        _sub(p_el, "CNPJ", doc_prest.zfill(14)[:14])
    if prest.get("IM"):
        _sub(p_el, "IM", str(prest["IM"])[:15])
    if prest.get("xNome"):
        _sub(p_el, "xNome", str(prest["xNome"])[:300])
    if prest.get("xLgr") or prest.get("CEP") or prest.get("cMun"):
        end_p = _sub(p_el, "end")
        end_nac = _sub(end_p, "endNac")
        _sub(end_nac, "cMun", _only_digits(prest.get("cMun") or c_loc_emi).zfill(7)[:7])
        _sub(end_nac, "CEP", _only_digits(prest.get("CEP") or "13201000").zfill(8)[:8])
        _sub(end_p, "xLgr", str(prest.get("xLgr") or "Rua da Fiscalizacao")[:255])
        _sub(end_p, "nro", str(prest.get("nro") or "100")[:60])
        _sub(end_p, "xBairro", str(prest.get("xBairro") or "Centro")[:60])

    reg_t = _sub(p_el, "regTrib")
    op_sn = str(prest.get("opSimpNac") or "1")
    _sub(reg_t, "opSimpNac", op_sn)
    if op_sn in ("2", "3") or prest.get("regApTribSN"):
        _sub(reg_t, "regApTribSN", str(prest.get("regApTribSN") or "1"))
    _sub(reg_t, "regEspTrib", str(prest.get("regEspTrib") or "0"))

    # Tomador
    doc_toma = _only_digits(toma.get("cnpj_cpf") or toma.get("CNPJ") or toma.get("CPF") or "")
    if doc_toma or toma.get("xNome"):
        t_el = _sub(inf, "toma")
        if doc_toma:
            if len(doc_toma) <= 11:
                _sub(t_el, "CPF", doc_toma.zfill(11)[:11])
            else:
                _sub(t_el, "CNPJ", doc_toma.zfill(14)[:14])
        else:
            _sub(t_el, "cNaoNIF", "0")
        if toma.get("IM"):
            _sub(t_el, "IM", str(toma["IM"])[:15])
        _sub(t_el, "xNome", str(toma.get("xNome") or "Tomador de Teste Ltda")[:300])
        if toma.get("xLgr") or toma.get("CEP") or toma.get("cMun"):
            end_t = _sub(t_el, "end")
            end_nac_t = _sub(end_t, "endNac")
            _sub(end_nac_t, "cMun", _only_digits(toma.get("cMun") or c_loc_emi).zfill(7)[:7])
            _sub(end_nac_t, "CEP", _only_digits(toma.get("CEP") or "13201000").zfill(8)[:8])
            _sub(end_t, "xLgr", str(toma.get("xLgr") or "Av. Jundiai")[:255])
            _sub(end_t, "nro", str(toma.get("nro") or "200")[:60])
            _sub(end_t, "xBairro", str(toma.get("xBairro") or "Centro")[:60])

    _sub(inf, "indDest", _clean_flag01(ident.get("indDest"), "0"))

    # Serviço
    s_el = _sub(inf, "serv")
    loc_p = _sub(s_el, "locPrest")
    _sub(loc_p, "cLocPrestacao", _only_digits(serv.get("cLocPrestacao") or c_loc_emi).zfill(7)[:7])
    c_serv = _sub(s_el, "cServ")
    _sub(c_serv, "cTribNac", _only_digits(serv.get("cTribNac") or "010101").zfill(6)[:6])
    if serv.get("cTribMun"):
        _sub(c_serv, "cTribMun", _only_digits(serv["cTribMun"]).zfill(3)[:3])
    if serv.get("cNBS"):
        _sub(c_serv, "cNBS", _only_digits(serv["cNBS"]).zfill(9)[:9])
    _sub(c_serv, "xDescServ", str(serv.get("xDescServ") or "Prestacao de servico conforme descricao fiscal."))

    # Valores
    v_el = _sub(inf, "valores")
    v_sp = _sub(v_el, "vServPrest")
    v_serv_val = float(val.get("vServ") or 1000.0)
    _sub(v_sp, "vServ", _fmt_dec(v_serv_val))

    if float(val.get("vDescIncond") or 0) > 0 or float(val.get("vDescCond") or 0) > 0:
        vd = _sub(v_el, "vDescCondIncond")
        if float(val.get("vDescIncond") or 0) > 0:
            _sub(vd, "vDescIncond", _fmt_dec(val.get("vDescIncond")))
        if float(val.get("vDescCond") or 0) > 0:
            _sub(vd, "vDescCond", _fmt_dec(val.get("vDescCond")))

    trib = _sub(v_el, "trib")
    t_mun = _sub(trib, "tribMun")
    _sub(t_mun, "tribISSQN", _clean_code(val.get("tribISSQN") or "1", "1"))
    _sub(t_mun, "tpRetISSQN", _clean_code(val.get("tpRetISSQN") or "1", "1"))
    if val.get("pAliq") is not None and str(val.get("pAliq")) != "":
        _sub(t_mun, "pAliq", _fmt_dec(val.get("pAliq")))

    # BLOQUEIO TRIBUTÁRIO: Simples Nacional NUNCA tem PIS/COFINS de Lucro Real ou retenções na fonte
    is_simples = op_sn in ("2", "3")
    has_fed = (not is_simples) and any(
        val.get(k) is not None and str(val.get(k)) != ""
        for k in ("cstPisCofins", "vPis", "vCofins", "vRetCP", "vRetIRRF", "vRetCSLL")
    )

    if has_fed:
        t_fed = _sub(trib, "tribFed")
        if val.get("cstPisCofins") is not None or float(val.get("vPis") or 0) > 0 or float(val.get("vCofins") or 0) > 0:
            pc = _sub(t_fed, "piscofins")
            _sub(pc, "CST", str(val.get("cstPisCofins") or "01").zfill(2)[:2])
            if val.get("vBCPisCofins") is not None:
                _sub(pc, "vBCPisCofins", _fmt_dec(val.get("vBCPisCofins")))
            if val.get("pAliqPis") is not None:
                _sub(pc, "pAliqPis", _fmt_dec(val.get("pAliqPis")))
            if val.get("pAliqCofins") is not None:
                _sub(pc, "pAliqCofins", _fmt_dec(val.get("pAliqCofins")))
            if val.get("vPis") is not None:
                _sub(pc, "vPis", _fmt_dec(val.get("vPis")))
            if val.get("vCofins") is not None:
                _sub(pc, "vCofins", _fmt_dec(val.get("vCofins")))
            if val.get("tpRetPisCofins") is not None:
                _sub(pc, "tpRetPisCofins", str(val.get("tpRetPisCofins")))
        if float(val.get("vRetCP") or 0) > 0:
            _sub(t_fed, "vRetCP", _fmt_dec(val.get("vRetCP")))
        if float(val.get("vRetIRRF") or 0) > 0:
            _sub(t_fed, "vRetIRRF", _fmt_dec(val.get("vRetIRRF")))
        if float(val.get("vRetCSLL") or 0) > 0:
            _sub(t_fed, "vRetCSLL", _fmt_dec(val.get("vRetCSLL")))

    tot_trib = _sub(trib, "totTrib")
    if is_simples and val.get("pTotTribSN") is not None:
        _sub(tot_trib, "pTotTribSN", _fmt_dec(val.get("pTotTribSN")))
    elif any(val.get(k) is not None for k in ("vTotTribFed", "vTotTribEst", "vTotTribMun")):
        vt = _sub(tot_trib, "vTotTrib")
        _sub(vt, "vTotTribFed", _fmt_dec(val.get("vTotTribFed") or 0))
        _sub(vt, "vTotTribEst", _fmt_dec(val.get("vTotTribEst") or 0))
        _sub(vt, "vTotTribMun", _fmt_dec(val.get("vTotTribMun") or 0))
    else:
        _sub(tot_trib, "indTotTrib", "0")

    if ibscbs_in:
        ibs_el = _sub(inf, "IBSCBS")
        if ibscbs_in.get("indFinal") is not None:
            _sub(ibs_el, "indFinal", _clean_flag01(ibscbs_in.get("indFinal"), "0"))
        if ibscbs_in.get("cIndOp"):
            _sub(ibs_el, "cIndOp", _only_digits(ibscbs_in["cIndOp"]).zfill(6)[:6])
        if ibscbs_in.get("tpOper") is not None:
            _sub(ibs_el, "tpOper", _clean_code(ibscbs_in.get("tpOper"), "1"))
        if ibscbs_in.get("tpEnteGov") is not None:
            _sub(ibs_el, "tpEnteGov", _clean_code(ibscbs_in.get("tpEnteGov"), "1"))
        v_ibs = _sub(ibs_el, "valores")
        t_ibs = _sub(v_ibs, "trib")
        _sub(t_ibs, "CST", str(ibscbs_in.get("CST") or "000").zfill(3)[:3])
        _sub(t_ibs, "cClassTrib", str(ibscbs_in.get("cClassTrib") or "000001").zfill(6)[:6])

    return root


def build_dps_v102_xml(dados: Dict[str, Any]) -> str:
    root = _build_dps_element(dados, with_xmlns=True)
    raw_bytes = ET.tostring(root, encoding="utf-8")
    return minidom.parseString(raw_bytes).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")


def build_nfse_v102_xml(dados: Dict[str, Any]) -> str:
    ns = "http://www.sped.fazenda.gov.br/nfse"
    ident = dados.get("identificacao") or {}
    prest = dados.get("prestador") or {}
    serv = dados.get("servico") or {}
    val = dados.get("valores") or {}
    ibscbs_in = dados.get("ibscbs") or {}
    calc = dados.get("ibscbs_calculado") or {}

    c_mun = _only_digits(ident.get("cLocEmi") or prest.get("cMun") or "3525904").zfill(7)[:7]
    amb = str(ident.get("tpAmb") or "2")
    doc_prest = _only_digits(prest.get("cnpj_cpf") or prest.get("CNPJ") or prest.get("CPF") or "44555666000177")
    is_cpf_prest = len(doc_prest) <= 11
    tp_insc = "1" if is_cpf_prest else "2"
    doc_pad = doc_prest.zfill(14)[:14]
    n_nfse_raw = str(int(_only_digits(ident.get("nNFSe") or ident.get("nDPS") or "1") or "1"))
    dh_proc = _normalize_dh_tz(ident.get("dhProc") or ident.get("dhEmi"))
    aamm = dh_proc[2:4] + dh_proc[5:7]
    amb_ger_id = str(ident.get("ambGer") or "1").strip()
    nfs_id = f"NFS{c_mun}{amb_ger_id}{tp_insc}{doc_pad}{n_nfse_raw.zfill(13)[:13]}{aamm}0000100000"

    root = ET.Element("NFSe", {"xmlns": ns, "versao": "1.02"})
    inf = _sub(root, "infNFSe")
    inf.set("Id", nfs_id)

    _sub(inf, "xLocEmi", str(ident.get("xLocEmi") or "Jundiai"))
    _sub(inf, "xLocPrestacao", str(ident.get("xLocPrestacao") or "Jundiai"))
    _sub(inf, "nNFSe", n_nfse_raw)
    _sub(inf, "cLocIncid", _only_digits(serv.get("cLocPrestacao") or c_mun).zfill(7)[:7])
    _sub(inf, "xLocIncid", str(ident.get("xLocIncid") or "Jundiai"))
    _sub(inf, "xTribNac", str(serv.get("xTribNac") or "Prestacao de servicos conforme codigo tributario nacional.")[:600])
    if serv.get("xNBS"):
        _sub(inf, "xNBS", str(serv["xNBS"])[:600])
    amb_ger = str(ident.get("ambGer") or "1").strip()
    _sub(inf, "verAplic", str(ident.get("verAplic") or "CalcRFB_1.0")[:20])
    _sub(inf, "ambGer", amb_ger)
    if amb_ger == "2":
        _sub(inf, "verCalcIBSCBS", "1.7.3")
    _sub(inf, "tpEmis", "1")
    if amb_ger == "2":
        _sub(inf, "procEmi", "1")
    _sub(inf, "cStat", "100")
    _sub(inf, "dhProc", dh_proc)
    _sub(inf, "nDFSe", n_nfse_raw)

    em = _sub(inf, "emit")
    if is_cpf_prest:
        _sub(em, "CPF", doc_prest.zfill(11)[:11])
    else:
        _sub(em, "CNPJ", doc_prest.zfill(14)[:14])
    if prest.get("IM"):
        _sub(em, "IM", str(prest["IM"])[:15])
    _sub(em, "xNome", str(prest.get("xNome") or "Prestador Teste Jundiai Ltda")[:300])
    end_n = _sub(em, "enderNac")
    _sub(end_n, "xLgr", str(prest.get("xLgr") or "Rua da Fiscalizacao")[:255])
    _sub(end_n, "nro", str(prest.get("nro") or "100")[:60])
    _sub(end_n, "xBairro", str(prest.get("xBairro") or "Centro")[:60])
    _sub(end_n, "cMun", c_mun)
    _sub(end_n, "UF", str(prest.get("UF") or "SP")[:2].upper())
    _sub(end_n, "CEP", _only_digits(prest.get("CEP") or "13201000").zfill(8)[:8])

    v_serv = float(val.get("vServ") or 1000.0)
    v_desc = float(val.get("vDescIncond") or 0.0)
    p_aliq = float(val.get("pAliq") if val.get("pAliq") is not None else 2.0)
    v_bc_iss = max(0.0, round(v_serv - v_desc, 2))
    v_issqn = round(v_bc_iss * (p_aliq / 100.0), 2) if str(val.get("tribISSQN") or "1") == "1" else 0.0
    tp_ret_iss = str(val.get("tpRetISSQN") or "1")
    v_ret_iss = v_issqn if tp_ret_iss in ("2", "3") else 0.0

    is_simples = str(prest.get("opSimpNac") or "1") in ("2", "3")
    v_ret_fed = 0.0
    if not is_simples:
        v_ret_fed = float(val.get("vRetCP") or 0) + float(val.get("vRetIRRF") or 0) + float(val.get("vRetCSLL") or 0)
        if str(val.get("tpRetPisCofins") or "") in ("1", "3", "4"):
            v_ret_fed += float(val.get("vPis") or 0) + float(val.get("vCofins") or 0)

    v_tot_ret = round(v_ret_iss + v_ret_fed, 2)
    v_liq = max(0.0, round(v_serv - v_desc - v_tot_ret, 2))

    v_el = _sub(inf, "valores")
    _sub(v_el, "vBC", _fmt_dec(v_bc_iss))
    _sub(v_el, "pAliqAplic", _fmt_dec(p_aliq))
    _sub(v_el, "vISSQN", _fmt_dec(v_issqn))
    _sub(v_el, "vTotalRet", _fmt_dec(v_tot_ret))
    _sub(v_el, "vLiq", _fmt_dec(v_liq))

    # IBSCBS
    v_bc_ibscbs = float(calc.get("vBC") if calc.get("vBC") is not None else v_bc_iss)
    p_ibs_uf = float(calc.get("pIBSUF") if calc.get("pIBSUF") is not None else 0.10)
    p_ibs_mun = float(calc.get("pIBSMun") if calc.get("pIBSMun") is not None else 0.00)
    p_cbs = float(calc.get("pCBS") if calc.get("pCBS") is not None else 0.90)

    p_red_uf = float(calc.get("pRedAliqUF") or 0.0)
    p_red_mun = float(calc.get("pRedAliqMun") or 0.0)
    p_red_cbs = float(calc.get("pRedAliqCBS") or 0.0)

    p_ef_uf = float(calc.get("pAliqEfetUF") if calc.get("pAliqEfetUF") is not None else round(p_ibs_uf * (1 - p_red_uf / 100.0), 2))
    p_ef_mun = float(calc.get("pAliqEfetMun") if calc.get("pAliqEfetMun") is not None else round(p_ibs_mun * (1 - p_red_mun / 100.0), 2))
    p_ef_cbs = float(calc.get("pAliqEfetCBS") if calc.get("pAliqEfetCBS") is not None else round(p_cbs * (1 - p_red_cbs / 100.0), 2))

    v_ibs_uf = float(calc.get("vIBSUF") if calc.get("vIBSUF") is not None else round(v_bc_ibscbs * p_ef_uf / 100.0, 2))
    v_ibs_mun = float(calc.get("vIBSMun") if calc.get("vIBSMun") is not None else round(v_bc_ibscbs * p_ef_mun / 100.0, 2))
    v_ibs_tot = round(v_ibs_uf + v_ibs_mun, 2)
    v_cbs = float(calc.get("vCBS") if calc.get("vCBS") is not None else round(v_bc_ibscbs * p_ef_cbs / 100.0, 2))

    if ibscbs_in or calc:
        ib = _sub(inf, "IBSCBS")
        _sub(ib, "cLocalidadeIncid", _only_digits(serv.get("cLocPrestacao") or c_mun).zfill(7)[:7])
        _sub(ib, "xLocalidadeIncid", str(ident.get("xLocIncid") or "Jundiai"))
        ib_val = _sub(ib, "valores")
        _sub(ib_val, "vBC", _fmt_dec(v_bc_ibscbs))
        uf_el = _sub(ib_val, "uf")
        _sub(uf_el, "pIBSUF", _fmt_dec(p_ibs_uf))
        if p_red_uf > 0:
            _sub(uf_el, "pRedAliqUF", _fmt_dec(p_red_uf))
        _sub(uf_el, "pAliqEfetUF", _fmt_dec(p_ef_uf))

        mun_el = _sub(ib_val, "mun")
        _sub(mun_el, "pIBSMun", _fmt_dec(p_ibs_mun))
        if p_red_mun > 0:
            _sub(mun_el, "pRedAliqMun", _fmt_dec(p_red_mun))
        _sub(mun_el, "pAliqEfetMun", _fmt_dec(p_ef_mun))

        fed_el = _sub(ib_val, "fed")
        _sub(fed_el, "pCBS", _fmt_dec(p_cbs))
        if p_red_cbs > 0:
            _sub(fed_el, "pRedAliqCBS", _fmt_dec(p_red_cbs))
        _sub(fed_el, "pAliqEfetCBS", _fmt_dec(p_ef_cbs))

        tot_c = _sub(ib, "totCIBS")
        _sub(tot_c, "vTotNF", _fmt_dec(v_serv))
        g_ibs = _sub(tot_c, "gIBS")
        _sub(g_ibs, "vIBSTot", _fmt_dec(v_ibs_tot))
        g_uf = _sub(g_ibs, "gIBSUFTot")
        _sub(g_uf, "vIBSUF", _fmt_dec(v_ibs_uf))
        g_mun = _sub(g_ibs, "gIBSMunTot")
        _sub(g_mun, "vIBSMun", _fmt_dec(v_ibs_mun))
        g_cbs = _sub(tot_c, "gCBS")
        _sub(g_cbs, "vCBS", _fmt_dec(v_cbs))

    dps_el = _build_dps_element(dados, with_xmlns=False)
    inf.append(dps_el)

    ds_ns = "http://www.w3.org/2000/09/xmldsig#"
    sig = _sub(root, "Signature")
    sig.set("xmlns", ds_ns)
    si = _sub(sig, "SignedInfo")
    cm = _sub(si, "CanonicalizationMethod")
    cm.set("Algorithm", "http://www.w3.org/TR/2001/REC-xml-c14n-20010315")
    sm = _sub(si, "SignatureMethod")
    sm.set("Algorithm", "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256")
    ref = _sub(si, "Reference")
    ref.set("URI", f"#{nfs_id}")
    trs = _sub(ref, "Transforms")
    t1 = _sub(trs, "Transform")
    t1.set("Algorithm", "http://www.w3.org/2000/09/xmldsig#enveloped-signature")
    t2 = _sub(trs, "Transform")
    t2.set("Algorithm", "http://www.w3.org/TR/2001/REC-xml-c14n-20010315")
    dm = _sub(ref, "DigestMethod")
    dm.set("Algorithm", "http://www.w3.org/2001/04/xmlenc#sha256")
    _sub(ref, "DigestValue", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    _sub(sig, "SignatureValue", "AAAA")
    ki = _sub(sig, "KeyInfo")
    x509 = _sub(ki, "X509Data")
    _sub(x509, "X509Certificate", "AAAA")

    raw_bytes = ET.tostring(root, encoding="utf-8")
    return minidom.parseString(raw_bytes).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")


async def _testar_xml_no_motor_rfb(xml_str: str, manager: EngineManager) -> Dict[str, Any]:
    """Extrai os dados do XML gerado e submete imediatamente aos motores oficiais da RFB."""
    try:
        parsed = parse_fiscal_xml(xml_str.encode("utf-8"))
        sug = parsed.get("payloadsSugeridos") or {}
        is_simples = str(parsed.get("CRT") or "") in ("1", "2") or str(parsed.get("opSimpNac") or "") in ("2", "3")
        dh = str(parsed.get("dhFatoGerador") or "")
        ano = int(dh[:4]) if dh[:4].isdigit() else 2026

        if is_simples:
            if ano < 2027:
                return {
                    "sucesso": False,
                    "aviso_fiscal": (
                        f"ATENÇÃO REGULATÓRIA: Fato gerador informado ({dh[:10]}) é anterior a 2027. "
                        "No Simples Nacional, o IBS/CBS não vigora em 2026 (período de teste restrito ao regime regular). "
                        "Para testar o cálculo do Simples Nacional na RFB, a data deve ser a partir de 2027-01-01."
                    ),
                    "codigo": "REGRA_SIMPLES_VIGENCIA_2027",
                }
            url = f"http://127.0.0.1:{manager.ports['simples_nacional']}/api/calculadora/observabilidade/simples-nacional/nao-assistido"
            p = sug.get("simplesNacionalNfse") or {}
            if not p.get("aliquotasEfetivas"):
                p["aliquotasEfetivas"] = {
                    "fatorR": False,
                    "impedimentoSublimite": False,
                    "anexoIII": {"pCBSSN": "0.90", "pIBSSN": "1.50", "semRedistribuicaoISS": {"pCBSSN": "0.90", "pIBSSN": "1.50"}},
                }
            res = await _tool_post_json(url, p)
            ok = res.get("http_status") == 200
            return {"sucesso": ok, "motor": "simples_nacional", "status": res.get("http_status"), "resposta": res.get("resposta")}
        else:
            url = f"http://127.0.0.1:{manager.ports['regime_regular']}/api/calculadora/observabilidade/regime-geral"
            p = sug.get("regimeRegular") or {}
            res = await _tool_post_json(url, p)
            ok = res.get("http_status") == 200
            return {"sucesso": ok, "motor": "regime_regular", "status": res.get("http_status"), "resposta": res.get("resposta")}
    except Exception as exc:
        return {"sucesso": False, "erro": str(exc)}


async def execute_tool(
    name: str,
    args: Dict[str, Any],
    manager: EngineManager,
    default_xsd_version: str = "v1.02",
) -> Dict[str, Any]:
    try:
        if name in ("gerar_e_validar_nfse_completa", "gerar_e_validar_dps_nfse"):
            ver = str(args.get("version") or default_xsd_version)
            dados = args.get("dados") or args
            xml_str = build_nfse_v102_xml(dados) if name == "gerar_e_validar_nfse_completa" else build_dps_v102_xml(dados)
            xsd_res = validate_xml_with_xsd(xml_str.encode("utf-8"), version=ver)
            rfb_test = await _testar_xml_no_motor_rfb(xml_str, manager)
            return {
                "xml": xml_str,
                "validacao_xsd": xsd_res,
                "teste_motor_rfb": rfb_test,
            }
        if name == "obter_estrutura_completa_dps":
            ver = str(args.get("version") or default_xsd_version)
            root_el = str(args.get("elemento_raiz") or "DPS")
            return {
                "version": ver,
                "arvore_xsd": build_xsd_tree_summary(version=ver, root_element=root_el, max_depth=10),
            }
        if name == "consultar_tabelas_rfb":
            return await _tool_consultar_tabelas(args, manager)
        if name == "validar_indicador_operacao_nfse":
            return await _tool_validar_indop(args, manager)
        if name == "calcular_regime_regular":
            return await _tool_post_json(
                f"http://127.0.0.1:{manager.ports['regime_regular']}/api/calculadora/observabilidade/regime-geral",
                args.get("payload", args),
            )
        if name == "calcular_simples_nacional":
            modo = str(args.get("modo") or "crt").lower()
            path = (
                "calculadora/observabilidade/simples-nacional/nao-assistido"
                if modo == "nfse"
                else "calculadora/observabilidade/simples-nacional"
            )
            return await _tool_post_json(
                f"http://127.0.0.1:{manager.ports['simples_nacional']}/api/{path}",
                args.get("payload", args),
            )
        if name == "calcular_base_unificada_nfse":
            return await _tool_post_json(
                f"http://127.0.0.1:{manager.ports['regime_regular']}/api/calculadora/base-calculo/base-calculo-unificada-nfse",
                args.get("payload", args),
            )
        if name == "analisar_xml_existente":
            xml_str = str(args.get("xml") or "")
            ver = str(args.get("xsd_version") or default_xsd_version)
            parsed = parse_fiscal_xml(xml_str.encode("utf-8"))
            xsd_res = validate_xml_with_xsd(xml_str.encode("utf-8"), version=ver)
            return {"resumo_xml": parsed, "validacao_xsd": xsd_res}
        if name == "inspecionar_xsd_nfse":
            return _tool_inspecionar_xsd(
                version=str(args.get("version") or default_xsd_version),
                termo=str(args.get("termo") or ""),
                arquivo=str(args.get("arquivo") or ""),
            )
        if name == "validar_xml_gerado_xsd":
            xml_str = str(args.get("xml") or "")
            ver = str(args.get("version") or default_xsd_version)
            return validate_xml_with_xsd(xml_str.encode("utf-8"), version=ver)

        return {"erro": f"Ferramenta desconhecida: {name}"}
    except Exception as exc:
        return {"erro": f"Falha ao executar {name}: {exc}"}


async def _tool_post_json(url: str, payload: Any) -> Dict[str, Any]:
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(url, json=payload)
    try:
        body = resp.json()
    except Exception:
        body = resp.text
    return {"http_status": resp.status_code, "resposta": body}


async def _tool_validar_indop(args: Dict[str, Any], manager: EngineManager) -> Dict[str, Any]:
    base = f"http://127.0.0.1:{manager.ports['regime_regular']}/api/calculadora/nfse"
    payload = {
        "cIndOp": str(args.get("cIndOp") or ""),
        "nbs": str(args.get("nbs") or ""),
        "cClassTrib": str(args.get("cClassTrib") or ""),
        "dataOcorrenciaFatoGerador": str(args.get("data") or _today_brt()),
    }
    if args.get("cTribNac"):
        payload["cTribNac"] = str(args["cTribNac"])
    async with httpx.AsyncClient(timeout=20.0) as client:
        r_val = await client.post(f"{base}/indicador-operacao/validate", json=payload)
        r_loc = await client.get(
            f"{base}/local-operacao",
            params={"cIndOp": payload["cIndOp"], "dataOcorrenciaFatoGerador": payload["dataOcorrenciaFatoGerador"]},
        )
    return {
        "validacao": r_val.json() if r_val.headers.get("content-type", "").startswith("application/json") else r_val.text,
        "local_operacao": r_loc.json() if r_loc.headers.get("content-type", "").startswith("application/json") else r_loc.text,
    }


async def _tool_consultar_tabelas(args: Dict[str, Any], manager: EngineManager) -> Dict[str, Any]:
    tipo = str(args.get("tipo") or "cclasstrib_cbs_ibs").lower()
    filtro = str(args.get("filtro") or "").strip().lower()
    data = str(args.get("data_vigencia") or _today_brt())
    base_reg = f"http://127.0.0.1:{manager.ports['regime_regular']}/api/calculadora"
    base_sim = f"http://127.0.0.1:{manager.ports['simples_nacional']}/api"

    url_map = {
        "cst_cbs_ibs": f"{base_reg}/dados-abertos/situacoes-tributarias/cbs-ibs?data={data}",
        "cclasstrib_cbs_ibs": f"{base_reg}/dados-abertos/classificacoes-tributarias/cbs-ibs?data={data}",
        "nbs": f"{base_reg}/dados-abertos/nbs/lista?data={data}",
        "ncm": f"{base_reg}/dados-abertos/ncm/vigentes?data={data}",
        "fundamentacoes": f"{base_reg}/dados-abertos/fundamentacoes-legais?data={data}",
        "municipios_sp": f"{base_reg}/dados-abertos/ufs/municipios?siglaUf=SP",
        "atividades_simples": f"{base_sim}/calculadora/simples-nacional/atividades?data={data}",
    }

    if tipo == "ncm_codigo" and filtro:
        url = f"{base_reg}/dados-abertos/ncm?ncm={filtro}&data={data}"
    elif tipo == "nbs_codigo" and filtro:
        url = f"{base_reg}/dados-abertos/nbs?nbs={filtro}&data={data}"
    else:
        url = url_map.get(tipo, url_map["cclasstrib_cbs_ibs"])

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(url)
    if resp.status_code != 200:
        return {"http_status": resp.status_code, "erro": resp.text[:400]}

    payload = resp.json()
    if isinstance(payload, list):
        if filtro:
            terms = [t for t in filtro.split() if t]
            filtered = [item for item in payload if all(t in str(item).lower() for t in terms)]
        else:
            filtered = payload
        return {
            "total_encontrado": len(filtered),
            "amostra": [_compact_item(x) for x in filtered[:12]],
        }
    return {"resultado": _compact_item(payload)}


def _tool_inspecionar_xsd(version: str, termo: str = "", arquivo: str = "") -> Dict[str, Any]:
    ver_dir = get_schemas_root() / version
    if not ver_dir.exists():
        return {"erro": f"Versão XSD '{version}' não instalada."}

    xsds = sorted(ver_dir.rglob("*.xsd"))
    if arquivo:
        xsds = [x for x in xsds if arquivo.lower() in x.name.lower()]
    if not xsds:
        return {"erro": "Nenhum arquivo .xsd correspondente encontrado."}

    if termo:
        termo_l = termo.lower()
        hits: List[Dict[str, Any]] = []
        for x in xsds:
            lines = x.read_text(encoding="utf-8", errors="replace").splitlines()
            for idx, line in enumerate(lines):
                if termo_l in line.lower():
                    start = max(0, idx - 2)
                    end = min(len(lines), idx + 30)
                    hits.append({
                        "arquivo": x.name,
                        "linha": idx + 1,
                        "trecho": "\n".join(lines[start:end]),
                    })
                    if len(hits) >= 4:
                        break
            if len(hits) >= 4:
                break
        return {"version": version, "termo": termo, "ocorrencias": hits}

    return {"version": version, "arquivos": [x.name for x in sorted(ver_dir.rglob("*.xsd"))]}


_DADOS_DESC = (
    "JSON com: identificacao {tpAmb('2'), dhEmi, dCompet, serie('1'), nDPS('1'), nNFSe('1'), tpEmit('1'), cLocEmi('3525904'), "
    "xLocEmi('Jundiai'), xLocPrestacao('Jundiai'), xLocIncid('Jundiai'), indDest('0')}; "
    "prestador {cnpj_cpf, IM, xNome, cMun, UF('SP'), CEP, xLgr, nro, xBairro, opSimpNac('1'=NãoOptante,'2'=MEI,'3'=ME/EPP), regApTribSN('1'|'2'|'3'), regEspTrib('0')}; "
    "tomador {cnpj_cpf, xNome, cMun, CEP, xLgr, nro, xBairro}; "
    "servico {cLocPrestacao, cTribNac(6dig), cTribMun(3dig), cNBS(9dig), xTribNac, xNBS, xDescServ}; "
    "valores {vServ, vDescIncond, tribISSQN('1'), tpRetISSQN('1'=Não Retido,'2'=Retido Tomador), pAliq, cstPisCofins('01'-somente se NÃO for Simples), vBCPisCofins, pAliqPis, pAliqCofins, vPis, vCofins, tpRetPisCofins, vRetCP, vRetIRRF, vRetCSLL, vTotTribFed, vTotTribEst, vTotTribMun, pTotTribSN}; "
    "ibscbs {indFinal('0'|'1'), cIndOp(6dig), tpOper('1'), CST('000'), cClassTrib('000001')}; "
    "ibscbs_calculado {vBC, pIBSUF, pRedAliqUF, pAliqEfetUF, vIBSUF, pIBSMun, pRedAliqMun, pAliqEfetMun, vIBSMun, pCBS, pRedAliqCBS, pAliqEfetCBS, vCBS}."
)

TOOL_DECLARATIONS: List[Dict[str, Any]] = [
    {
        "name": "gerar_e_validar_nfse_completa",
        "description": "Gera XML completo da NFS-e v1.02 (<NFSe><infNFSe>...<IBSCBS>...<DPS>...<Signature>) para uso no DANFSe e no ADN, validando no XSD E testando nos motores da RFB.",
        "parameters": {"type": "OBJECT", "properties": {"version": {"type": "STRING"}, "dados": {"type": "OBJECT", "description": _DADOS_DESC}}, "required": ["dados"]},
    },
    {
        "name": "gerar_e_validar_dps_nfse",
        "description": "Gera XML de DPS isolada (<DPS versao='1.02'>) para emissão na Sefin, validando no XSD E testando nos motores da RFB.",
        "parameters": {"type": "OBJECT", "properties": {"version": {"type": "STRING"}, "dados": {"type": "OBJECT", "description": _DADOS_DESC}}, "required": ["dados"]},
    },
    {
        "name": "consultar_tabelas_rfb",
        "description": "Consulta tabelas oficiais do SQLite (CST, cClassTrib, NBS, NCM, municípios SP, fundamentações e atividades Simples).",
        "parameters": {"type": "OBJECT", "properties": {"tipo": {"type": "STRING"}, "filtro": {"type": "STRING"}, "data_vigencia": {"type": "STRING"}}, "required": ["tipo"]},
    },
    {
        "name": "validar_indicador_operacao_nfse",
        "description": "Valida cIndOp + NBS + cClassTrib na NFS-e e retorna o local de incidência.",
        "parameters": {"type": "OBJECT", "properties": {"cIndOp": {"type": "STRING"}, "nbs": {"type": "STRING"}, "cClassTrib": {"type": "STRING"}, "data": {"type": "STRING"}, "cTribNac": {"type": "STRING"}}, "required": ["cIndOp", "nbs", "cClassTrib", "data"]},
    },
    {
        "name": "calcular_regime_regular",
        "description": "Calcula CBS, IBS e IS no motor oficial do Regime Regular (18081).",
        "parameters": {"type": "OBJECT", "properties": {"payload": {"type": "OBJECT"}}, "required": ["payload"]},
    },
    {
        "name": "calcular_simples_nacional",
        "description": "Calcula CBS e IBS no motor do Simples Nacional (18082). Lembrete: para tpDoc=91 (NFS-e), a vigência no motor inicia em 2027-01-01.",
        "parameters": {"type": "OBJECT", "properties": {"modo": {"type": "STRING"}, "payload": {"type": "OBJECT"}}, "required": ["modo", "payload"]},
    },
    {
        "name": "calcular_base_unificada_nfse",
        "description": "Calcula a base limpa de CBS/IBS da NFS-e.",
        "parameters": {"type": "OBJECT", "properties": {"payload": {"type": "OBJECT"}}, "required": ["payload"]},
    },
    {
        "name": "analisar_xml_existente",
        "description": "Analisa um XML existente e valida contra o XSD.",
        "parameters": {"type": "OBJECT", "properties": {"xml": {"type": "STRING"}, "xsd_version": {"type": "STRING"}}, "required": ["xml"]},
    },
    {
        "name": "obter_estrutura_completa_dps",
        "description": "Retorna a árvore completa do XSD.",
        "parameters": {"type": "OBJECT", "properties": {"version": {"type": "STRING"}, "elemento_raiz": {"type": "STRING"}}, "required": ["version"]},
    },
    {
        "name": "validar_xml_gerado_xsd",
        "description": "Valida manualmente uma string XML contra o XSD oficial.",
        "parameters": {"type": "OBJECT", "properties": {"xml": {"type": "STRING"}, "version": {"type": "STRING"}}, "required": ["xml"]},
    },
]
