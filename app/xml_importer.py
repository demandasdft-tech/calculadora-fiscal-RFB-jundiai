import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List


def _local(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _child(el: ET.Element | None, name: str) -> ET.Element | None:
    if el is None:
        return None
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _path(el: ET.Element | None, names: List[str]) -> ET.Element | None:
    curr = el
    for n in names:
        curr = _child(curr, n)
        if curr is None:
            return None
    return curr


def _text(el: ET.Element | None, names: List[str], default: str = "") -> str:
    node = _path(el, names) if names else el
    if node is None or node.text is None:
        return default
    return node.text.strip()


def _find_first(el: ET.Element | None, target_name: str) -> ET.Element | None:
    if el is None:
        return None
    for node in el.iter():
        if _local(node.tag) == target_name:
            return node
    return None


def _to_float(val: str, default: float = 0.0) -> float:
    try:
        return float(val.replace(",", ".")) if val else default
    except ValueError:
        return default


def _ensure_iso_tz(dh: str) -> str:
    val = (dh or "").strip()
    if not val:
        return datetime.now(timezone(timedelta(hours=-3))).strftime("%Y-%m-%dT%H:%M:%S-03:00")
    if len(val) == 10:
        return f"{val}T10:00:00-03:00"
    if len(val) == 16:
        return f"{val}:00-03:00"
    if len(val) == 19:
        return f"{val}-03:00"
    return val


def _build_suggested_payloads(parsed: Dict[str, Any]) -> Dict[str, Any]:
    dh = _ensure_iso_tz(parsed.get("dhFatoGerador", ""))
    data_ymd = dh[:10]
    tp_doc = str(parsed.get("tpDoc", "55"))
    mun = int(parsed.get("municipio", 3525904))
    uf = str(parsed.get("uf", "SP"))
    itens = parsed.get("itens") or []
    bu = parsed.get("baseUnificadaSugestao") or {}

    reg_itens = []
    for idx, it in enumerate(itens, start=1):
        obj = {
            "numero": idx,
            "cst": str(it.get("cst") or "000"),
            "cClassTrib": str(it.get("cClassTrib") or "000001"),
            "baseCalculo": round(float(it.get("baseCalculo") or 0.0), 2),
        }
        if it.get("tipo") == "servico" and it.get("nbs"):
            obj["nbs"] = str(it["nbs"])
        elif it.get("ncm"):
            obj["ncm"] = str(it["ncm"])
        reg_itens.append(obj)

    regime_regular = {
        "id": "xml-importado",
        "versao": "1.0.0",
        "dhFatoGerador": dh,
        "municipio": mun,
        "uf": uf,
        "tpDoc": int(tp_doc) if tp_doc.isdigit() else 55,
        "itens": reg_itens,
    }

    base_unificada_merc = {
        "anoFatoGerador": int(bu.get("ano") or 2026),
        "tipoDocumento": int(bu.get("tpDoc") or 55) if str(bu.get("tpDoc") or "55") in ("55", "65") else 55,
        "natureza": bu.get("natureza") or "bem",
        "vProd": round(float(bu.get("vProd") or 0.0), 2),
        "vDesc": round(float(bu.get("vDesc") or 0.0), 2),
        "vFrete": round(float(bu.get("vFrete") or 0.0), 2),
        "vOutro": round(float(bu.get("vOutro") or 0.0), 2),
        "vICMS": round(float(bu.get("vICMS") or 0.0), 2),
        "vPIS": round(float(bu.get("vPIS") or 0.0), 2),
        "vCOFINS": round(float(bu.get("vCOFINS") or 0.0), 2),
        "vISSQN": round(float(bu.get("vISSQN") or 0.0), 2),
    }

    op_simp = int(parsed.get("opSimpNac") or bu.get("opSimpNac") or 1)
    base_unificada_nfse: Dict[str, Any] = {
        "anoFatoGerador": int(bu.get("ano") or 2026),
        "opSimpNac": op_simp,
        "situacao": "comum",
        "vServ": round(float(bu.get("vProd") or 0.0), 2),
        "vDescIncond": round(float(bu.get("vDesc") or 0.0), 2),
        "vISSQN": round(float(bu.get("vISSQN") or 0.0), 2),
        "vPIS": round(float(bu.get("vPIS") or 0.0), 2),
        "vCOFINS": round(float(bu.get("vCOFINS") or 0.0), 2),
    }
    if op_simp in (2, 3):
        base_unificada_nfse["regApIBSCBSSN"] = int(parsed.get("regApIBSCBSSN") or 1)

    simples_nfse = {
        "id": "xml-simples-nfse",
        "versao": "1.0.0",
        "data": data_ymd,
        "tpDoc": "91",
        "opSimpNac": str(parsed.get("opSimpNac") or "3"),
        "regApIBSCBSSN": str(parsed.get("regApIBSCBSSN") or "1"),
        "regApTribSN": str(parsed.get("regApTribSN") or "1"),
        "aliquotasEfetivas": None,
        "itens": [
            {
                "numero": idx,
                "cAtivSN": it.get("cAtivSN") or None,
                "cClassTrib": str(it.get("cClassTrib") or "000001"),
                "nbs": it.get("nbs") or None,
                "ncm": it.get("ncm") or None,
                "baseCalculo": f"{float(it.get('baseCalculo') or 0.0):.2f}",
                "valorImpostoSeletivo": "0.00",
                "tribISSQN": str(parsed.get("tribISSQN") or "1"),
                "tpRetISSQN": str(parsed.get("tpRetISSQN") or "1"),
            }
            for idx, it in enumerate(itens, start=1)
        ],
    }

    simples_crt = {
        "id": "xml-simples-crt",
        "versao": "1.0.0",
        "data": data_ymd,
        "tpDoc": tp_doc if tp_doc != "91" else "55",
        "CRT": str(parsed.get("CRT") or "1"),
        "itens": [
            {
                "numero": idx,
                "cAtivSN": it.get("cAtivSN") or None,
                "cClassTrib": str(it.get("cClassTrib") or "000001"),
                "nbs": it.get("nbs") or None,
                "ncm": it.get("ncm") or None,
                "baseCalculo": f"{float(it.get('baseCalculo') or 0.0):.2f}",
                "valorImpostoSeletivo": "0.00",
                "pIBSSN": None,
                "pCBSSN": None,
            }
            for idx, it in enumerate(itens, start=1)
        ],
    }

    return {
        "regimeRegular": regime_regular,
        "baseUnificadaMercadorias": base_unificada_merc,
        "baseUnificadaNfse": base_unificada_nfse,
        "simplesNacionalNfse": simples_nfse,
        "simplesNacionalCrt": simples_crt,
    }


def parse_fiscal_xml(xml_bytes: bytes) -> Dict[str, Any]:
    root = ET.fromstring(xml_bytes)
    root_name = _local(root.tag)

    inf_nfe = _find_first(root, "infNFe")
    if inf_nfe is not None:
        res = _parse_nfe(root, inf_nfe)
        res["payloadsSugeridos"] = _build_suggested_payloads(res)
        return res

    inf_nfse = _find_first(root, "infNFSe")
    dps = _find_first(root, "DPS") or _find_first(root, "infDPS")
    if inf_nfse is not None or dps is not None or "NFSe" in root_name or "DPS" in root_name:
        res = _parse_nfse(root, inf_nfse, dps)
        res["payloadsSugeridos"] = _build_suggested_payloads(res)
        return res

    raise ValueError("XML não reconhecido como NF-e, NFC-e ou NFS-e Padrão Nacional.")


def _parse_nfe(root: ET.Element, inf_nfe: ET.Element) -> Dict[str, Any]:
    ide = _child(inf_nfe, "ide")
    emit = _child(inf_nfe, "emit")
    dest = _child(inf_nfe, "dest")
    total = _child(inf_nfe, "total")
    icms_tot = _child(total, "ICMSTot")
    issqn_tot = _child(total, "ISSQNtot")
    ret_trib = _child(total, "retTrib")
    ibscbs_tot = _child(total, "IBSCBSTot")

    dh_emi = _text(ide, ["dhEmi"]) or _text(ide, ["dEmi"])
    c_mun = _text(ide, ["cMunFG"]) or _text(emit, ["enderEmit", "cMun"]) or "3525904"
    uf = _text(emit, ["enderEmit", "UF"]) or "SP"
    mod = _text(ide, ["mod"]) or "55"
    crt = _text(emit, ["CRT"]) or "3"
    chave = inf_nfe.attrib.get("Id", "").replace("NFe", "")

    itens: List[Dict[str, Any]] = []
    itens_detalhados: List[Dict[str, Any]] = []

    for det in [c for c in inf_nfe if _local(c.tag) == "det"]:
        n_item = int(det.attrib.get("nItem", len(itens) + 1))
        prod = _child(det, "prod")
        imposto = _child(det, "imposto")

        x_prod = _text(prod, ["xProd"])
        ncm = _text(prod, ["NCM"])
        cfop = _text(prod, ["CFOP"])
        v_prod = _to_float(_text(prod, ["vProd"]))
        v_frete = _to_float(_text(prod, ["vFrete"]))
        v_seg = _to_float(_text(prod, ["vSeg"]))
        v_outro = _to_float(_text(prod, ["vOutro"]))
        v_desc = _to_float(_text(prod, ["vDesc"]))
        q_com = _to_float(_text(prod, ["qCom"]), 1.0)
        u_com = _text(prod, ["uCom"]) or "UN"

        icms_grp = _child(imposto, "ICMS")
        icms_det = list(icms_grp)[0] if icms_grp is not None and len(list(icms_grp)) else None
        v_bc_icms = _to_float(_text(icms_det, ["vBC"]))
        p_icms = _to_float(_text(icms_det, ["pICMS"]))
        v_icms = _to_float(_text(icms_det, ["vICMS"]))
        cst_icms = _text(icms_det, ["CST"]) or _text(icms_det, ["CSOSN"])

        ipi_grp = _child(imposto, "IPI")
        v_ipi = _to_float(_text(_find_first(ipi_grp, "vIPI"), []))

        pis_grp = _child(imposto, "PIS")
        pis_det = list(pis_grp)[0] if pis_grp is not None and len(list(pis_grp)) else None
        v_pis = _to_float(_text(pis_det, ["vPIS"]))
        p_pis = _to_float(_text(pis_det, ["pPIS"]))

        cof_grp = _child(imposto, "COFINS")
        cof_det = list(cof_grp)[0] if cof_grp is not None and len(list(cof_grp)) else None
        v_cofins = _to_float(_text(cof_det, ["vCOFINS"]))
        p_cofins = _to_float(_text(cof_det, ["pCOFINS"]))

        iss_grp = _child(imposto, "ISSQN")
        v_iss_item = _to_float(_text(iss_grp, ["vISSQN"]))
        v_bc_iss_item = _to_float(_text(iss_grp, ["vBC"]))
        p_aliq_iss_item = _to_float(_text(iss_grp, ["vAliq"]))
        c_list_serv = _text(iss_grp, ["cListServ"])

        ibscbs = _child(imposto, "IBSCBS")
        cst = _text(ibscbs, ["CST"]) or "000"
        c_class_trib = _text(ibscbs, ["cClassTrib"]) or "000001"
        g_ibscbs = _child(ibscbs, "gIBSCBS")
        ibs_cbs_decl = {
            "cst": _text(ibscbs, ["CST"]),
            "cClassTrib": _text(ibscbs, ["cClassTrib"]),
            "vBC": _to_float(_text(g_ibscbs, ["vBC"])),
            "vIBSUF": _to_float(_text(g_ibscbs, ["gIBSUF", "vIBSUF"])),
            "vIBSMun": _to_float(_text(g_ibscbs, ["gIBSMun", "vIBSMun"])),
            "vIBS": _to_float(_text(g_ibscbs, ["vIBS"])),
            "vCBS": _to_float(_text(g_ibscbs, ["gCBS", "vCBS"])),
        }

        bc_estimada = max(0.0, round(v_prod + v_frete + v_seg + v_outro - v_desc, 2))
        tipo_item = "servico" if v_iss_item > 0 or c_list_serv else "mercadoria"

        itens.append({
            "numero": n_item,
            "tipo": tipo_item,
            "ncm": "" if tipo_item == "servico" else ncm,
            "nbs": "",
            "cst": cst,
            "cClassTrib": c_class_trib,
            "baseCalculo": bc_estimada,
            "quantidade": q_com,
            "unidade": u_com,
        })

        itens_detalhados.append({
            "numero": n_item,
            "descricao": x_prod,
            "ncm": ncm,
            "cfop": cfop,
            "vProd": v_prod,
            "vDesc": v_desc,
            "icms": {"cst": cst_icms, "vBC": v_bc_icms, "pICMS": p_icms, "vICMS": v_icms},
            "ipi": v_ipi,
            "pis": {"pPIS": p_pis, "vPIS": v_pis},
            "cofins": {"pCOFINS": p_cofins, "vCOFINS": v_cofins},
            "issqn": {"cListServ": c_list_serv, "vBC": v_bc_iss_item, "pAliq": p_aliq_iss_item, "vISSQN": v_iss_item},
            "ibscbsDeclarado": ibs_cbs_decl,
        })

    v_prod_tot = _to_float(_text(icms_tot, ["vProd"]))
    v_desc_tot = _to_float(_text(icms_tot, ["vDesc"]))
    v_frete_tot = _to_float(_text(icms_tot, ["vFrete"]))
    v_seg_tot = _to_float(_text(icms_tot, ["vSeg"]))
    v_outro_tot = _to_float(_text(icms_tot, ["vOutro"]))
    v_icms_tot = _to_float(_text(icms_tot, ["vICMS"]))
    v_pis_tot = _to_float(_text(icms_tot, ["vPIS"])) + _to_float(_text(issqn_tot, ["vPIS"]))
    v_cof_tot = _to_float(_text(icms_tot, ["vCOFINS"])) + _to_float(_text(issqn_tot, ["vCOFINS"]))
    v_iss_tot = _to_float(_text(issqn_tot, ["vISS"]))
    v_nf = _to_float(_text(icms_tot, ["vNF"]))

    resumo_fiscal = {
        "tipoDocumento": f"NF-e / NFC-e (Modelo {mod})",
        "identificacao": {
            "numero": _text(ide, ["nNF"]),
            "serie": _text(ide, ["serie"]),
            "chave": chave,
            "dhEmissao": dh_emi,
            "naturezaOperacao": _text(ide, ["natOp"]),
            "municipioFG": c_mun,
            "uf": uf,
        },
        "prestadorEmitente": {
            "documento": _text(emit, ["CNPJ"]) or _text(emit, ["CPF"]),
            "nome": _text(emit, ["xNome"]),
            "im": _text(emit, ["IM"]),
            "ie": _text(emit, ["IE"]),
            "municipio": _text(emit, ["enderEmit", "xMun"]),
            "uf": _text(emit, ["enderEmit", "UF"]),
            "crt": crt,
        },
        "tomadorDestinatario": {
            "documento": _text(dest, ["CNPJ"]) or _text(dest, ["CPF"]),
            "nome": _text(dest, ["xNome"]),
            "municipio": _text(dest, ["enderDest", "xMun"]),
            "uf": _text(dest, ["enderDest", "UF"]),
        },
        "totaisNota": {
            "vProd": v_prod_tot,
            "vServ": _to_float(_text(issqn_tot, ["vServ"])),
            "vDesc": v_desc_tot,
            "vFrete": v_frete_tot,
            "vOutro": v_seg_tot + v_outro_tot,
            "vNF": v_nf,
            "vTotTrib": _to_float(_text(icms_tot, ["vTotTrib"])),
        },
        "issqn": {
            "vServ": _to_float(_text(issqn_tot, ["vServ"])),
            "vBC": _to_float(_text(issqn_tot, ["vBC"])),
            "vISSQN": v_iss_tot,
            "pAliq": None,
            "tributacao": "Ver itens ISSQN da NF-e" if v_iss_tot > 0 else "Sem ISSQN destacado",
            "retencao": "-",
            "conferenciaMatematica": None,
        },
        "tributosEstaduais": {
            "vBCICMS": _to_float(_text(icms_tot, ["vBC"])),
            "vICMS": v_icms_tot,
            "vICMSST": _to_float(_text(icms_tot, ["vST"])),
            "vFCP": _to_float(_text(icms_tot, ["vFCP"])),
            "vIPI": _to_float(_text(icms_tot, ["vIPI"])),
            "vII": _to_float(_text(icms_tot, ["vII"])),
        },
        "tributosFederaisRetencoes": {
            "cstPisCofins": "-",
            "vBCPisCofins": 0.0,
            "pAliqPis": 0.0,
            "vPIS": v_pis_tot,
            "pAliqCofins": 0.0,
            "vCOFINS": v_cof_tot,
            "retencaoPisCofins": "-",
            "vRetPIS": _to_float(_text(ret_trib, ["vRetPIS"])),
            "vRetCOFINS": _to_float(_text(ret_trib, ["vRetCOFINS"])),
            "vRetCSLL": _to_float(_text(ret_trib, ["vRetCSLL"])),
            "vBCIRRF": _to_float(_text(ret_trib, ["vBCIRRF"])),
            "vRetIRRF": _to_float(_text(ret_trib, ["vIRRF"])),
            "vRetCP_INSS": _to_float(_text(ret_trib, ["vRetPrev"])),
        },
        "ibscbsDeclarado": {
            "vBC": _to_float(_text(ibscbs_tot, ["vBCIBSCBS"])),
            "vIBS": _to_float(_text(ibscbs_tot, ["gIBS", "vIBS"])),
            "vCBS": _to_float(_text(ibscbs_tot, ["gCBS", "vCBS"])),
        },
        "itensDetalhados": itens_detalhados,
    }

    return {
        "documento": "NF-e/NFC-e",
        "tpDoc": mod,
        "CRT": crt,
        "dhFatoGerador": dh_emi or "2026-06-15T10:00:00-03:00",
        "municipio": int(c_mun) if c_mun.isdigit() else 3525904,
        "uf": uf,
        "itens": itens,
        "baseUnificadaSugestao": {
            "ano": int((dh_emi or "2026")[:4]) if (dh_emi or "2026")[:4].isdigit() else 2026,
            "tpDoc": mod,
            "natureza": "servico" if v_iss_tot > 0 and v_prod_tot == 0 else "bem",
            "vProd": v_prod_tot or _to_float(_text(issqn_tot, ["vServ"])),
            "vDesc": v_desc_tot,
            "vFrete": v_frete_tot,
            "vOutro": v_seg_tot + v_outro_tot,
            "vICMS": v_icms_tot,
            "vPIS": v_pis_tot,
            "vCOFINS": v_cof_tot,
            "vISSQN": v_iss_tot,
        },
        "resumoFiscal": resumo_fiscal,
    }


def _parse_nfse(root: ET.Element, inf_nfse: ET.Element | None, dps: ET.Element | None) -> Dict[str, Any]:
    inf_dps = _child(dps, "infDPS") if dps is not None else _find_first(root, "infDPS")
    emit_nfse = _child(inf_nfse, "emit")
    prest = _child(inf_dps, "prest")
    reg_trib = _child(prest, "regTrib")
    toma = _child(inf_dps, "toma")
    serv = _child(inf_dps, "serv")
    loc_prest = _child(serv, "locPrest")
    c_serv = _child(serv, "cServ")
    dps_valores = _child(inf_dps, "valores")
    nfse_valores = _child(inf_nfse, "valores")

    trib = _child(dps_valores, "trib")
    trib_mun = _child(trib, "tribMun")
    trib_fed = _child(trib, "tribFed")
    piscofins = _child(trib_fed, "piscofins")
    tot_trib = _child(trib, "totTrib")
    v_tot_trib_grp = _child(tot_trib, "vTotTrib")

    dps_ibscbs = _child(inf_dps, "IBSCBS")
    dps_g_ibscbs = _child(dps_ibscbs, "gIBSCBS")
    nfse_ibscbs = _child(inf_nfse, "IBSCBS")
    nfse_ibscbs_val = _child(nfse_ibscbs, "valores")
    nfse_tot_cibs = _child(nfse_ibscbs, "totCIBS")

    dh_emi = _text(inf_dps, ["dhEmi"]) or _text(inf_dps, ["dCompet"])
    c_mun = (
        _text(loc_prest, ["cLocPrestacao"])
        or _text(inf_nfse, ["cLocIncid"])
        or _text(inf_dps, ["cLocEmi"])
        or "3525904"
    )
    op_simp_nac = _text(reg_trib, ["opSimpNac"]) or "1"
    reg_ap_trib_sn = _text(reg_trib, ["regApTribSN"]) or "1"
    reg_ap_ibscbs_sn = _text(reg_trib, ["regApIBSCBSSN"]) or "1"
    c_nbs = _text(c_serv, ["cNBS"])
    c_trib_nac = _text(c_serv, ["cTribNac"])
    c_trib_mun = _text(c_serv, ["cTribMun"])
    c_ind_op = _text(dps_ibscbs, ["cIndOp"])
    cst = _text(dps_ibscbs, ["valores", "trib", "CST"]) or _text(dps_g_ibscbs, ["CST"]) or _text(dps_ibscbs, ["CST"]) or "000"
    c_class_trib = _text(dps_ibscbs, ["valores", "trib", "cClassTrib"]) or _text(dps_g_ibscbs, ["cClassTrib"]) or _text(dps_ibscbs, ["cClassTrib"]) or "000001"
    c_ativ_sn = _text(reg_trib, ["cAtvSN"])

    v_serv = _to_float(_text(dps_valores, ["vServPrest", "vServ"]))
    v_desc_incond = _to_float(_text(dps_valores, ["vDescCondIncond", "vDescIncond"]))
    v_desc_cond = _to_float(_text(dps_valores, ["vDescCondIncond", "vDescCond"]))
    v_dr = _to_float(_text(dps_valores, ["vDedRed", "vDR"])) or _to_float(_text(nfse_valores, ["vCalcDR"]))
    v_calc_bm = _to_float(_text(nfse_valores, ["vCalcBM"]))

    v_bc_iss = _to_float(_text(nfse_valores, ["vBC"]))
    if v_bc_iss == 0 and v_serv > 0:
        v_bc_iss = max(0.0, round(v_serv - v_desc_incond - v_dr - v_calc_bm, 2))

    p_aliq_iss = _to_float(_text(nfse_valores, ["pAliqAplic"])) or _to_float(_text(trib_mun, ["pAliq"]))
    v_issqn = _to_float(_text(nfse_valores, ["vISSQN"])) or _to_float(_text(trib_mun, ["vISSQN"]))
    v_total_ret = _to_float(_text(nfse_valores, ["vTotalRet"]))
    v_liq = _to_float(_text(nfse_valores, ["vLiq"]))

    trib_issqn_cod = _text(trib_mun, ["tribISSQN"])
    trib_issqn_map = {
        "1": "1 - Operação tributável",
        "2": "2 - Imunidade",
        "3": "3 - Exportação de serviço",
        "4": "4 - Não incidência",
    }
    tp_ret_iss_cod = _text(trib_mun, ["tpRetISSQN"])
    tp_ret_iss_map = {
        "1": "1 - Não Retido",
        "2": "2 - Retido pelo Tomador",
        "3": "3 - Retido pelo Intermediário",
    }

    iss_esperado = round(v_bc_iss * (p_aliq_iss / 100.0), 2) if (v_bc_iss > 0 and p_aliq_iss > 0) else 0.0
    diff_iss = round(v_issqn - iss_esperado, 2)
    conferencia_iss = None
    if p_aliq_iss > 0 and v_bc_iss > 0:
        conferencia_iss = {
            "issCalculadoBaseAliq": iss_esperado,
            "issDeclaradoXml": v_issqn,
            "diferenca": diff_iss,
            "bate": abs(diff_iss) <= 0.02,
        }

    cst_pc = _text(piscofins, ["CST"])
    v_bc_pc = _to_float(_text(piscofins, ["vBCPisCofins"]))
    p_pis = _to_float(_text(piscofins, ["pAliqPis"]))
    p_cof = _to_float(_text(piscofins, ["pAliqCofins"]))
    v_pis = _to_float(_text(piscofins, ["vPis"]))
    v_cofins = _to_float(_text(piscofins, ["vCofins"]))
    tp_ret_pc = _text(piscofins, ["tpRetPisCofins"])
    tp_ret_pc_map = {
        "1": "1 - Retido",
        "2": "2 - Não Retido",
        "3": "3 - PIS Retido / COFINS Não Retido",
        "4": "4 - PIS Não Retido / COFINS Retido",
    }

    v_ret_cp = _to_float(_text(trib_fed, ["vRetCP"]))
    v_ret_irrf = _to_float(_text(trib_fed, ["vRetIRRF"]))
    v_ret_csll = _to_float(_text(trib_fed, ["vRetCSLL"]))

    v_tot_trib_sum = (
        _to_float(_text(v_tot_trib_grp, ["vTotTribFed"]))
        + _to_float(_text(v_tot_trib_grp, ["vTotTribEst"]))
        + _to_float(_text(v_tot_trib_grp, ["vTotTribMun"]))
    )

    if dh_emi and len(dh_emi) == 10:
        dh_emi = f"{dh_emi}T10:00:00-03:00"

    simp_map = {
        "1": "1 - Não Optante",
        "2": "2 - Optante MEI",
        "3": "3 - Optante ME/EPP",
    }

    resumo_fiscal = {
        "tipoDocumento": "NFS-e Padrão Nacional",
        "identificacao": {
            "numero": _text(inf_nfse, ["nNFSe"]) or _text(inf_dps, ["nDPS"]),
            "serie": _text(inf_dps, ["serie"]),
            "chave": (inf_nfse.attrib.get("Id", "") if inf_nfse is not None else ""),
            "dhEmissao": dh_emi,
            "competencia": _text(inf_dps, ["dCompet"]),
            "localEmissao": _text(inf_nfse, ["xLocEmi"]),
            "localPrestacao": _text(inf_nfse, ["xLocPrestacao"]) or c_mun,
            "codigoLocalIncidencia": _text(inf_nfse, ["cLocIncid"]) or c_mun,
            "cTribNac": f"{c_trib_nac} - {_text(inf_nfse, ['xTribNac'])}".strip(" -"),
            "cTribMun": c_trib_mun,
            "cNBS": f"{c_nbs} - {_text(inf_nfse, ['xNBS'])}".strip(" -"),
            "descricaoServico": _text(c_serv, ["xDescServ"]),
        },
        "prestadorEmitente": {
            "documento": _text(prest, ["CNPJ"]) or _text(prest, ["CPF"]) or _text(emit_nfse, ["CNPJ"]) or _text(emit_nfse, ["CPF"]),
            "nome": _text(prest, ["xNome"]) or _text(emit_nfse, ["xNome"]),
            "im": _text(prest, ["IM"]) or _text(emit_nfse, ["IM"]),
            "simplesNacional": simp_map.get(op_simp_nac, op_simp_nac),
            "cAtivSN": c_ativ_sn,
        },
        "tomadorDestinatario": {
            "documento": _text(toma, ["CNPJ"]) or _text(toma, ["CPF"]),
            "nome": _text(toma, ["xNome"]),
            "im": _text(toma, ["IM"]),
            "municipio": _text(toma, ["end", "endNac", "cMun"]),
            "uf": _text(toma, ["end", "endNac", "UF"]),
        },
        "totaisNota": {
            "vServ": v_serv,
            "vDescIncond": v_desc_incond,
            "vDescCond": v_desc_cond,
            "vDeducoes": v_dr,
            "vBeneficioMun": v_calc_bm,
            "vTotalRetencoes": v_total_ret,
            "vLiq": v_liq,
            "vTotTribAprox": v_tot_trib_sum,
        },
        "issqn": {
            "vServ": v_serv,
            "vBC": v_bc_iss,
            "pAliq": p_aliq_iss,
            "vISSQN": v_issqn,
            "tributacao": trib_issqn_map.get(trib_issqn_cod, trib_issqn_cod or "-"),
            "retencao": tp_ret_iss_map.get(tp_ret_iss_cod, tp_ret_iss_cod or "-"),
            "tpBM": _text(nfse_valores, ["tpBM"]),
            "conferenciaMatematica": conferencia_iss,
        },
        "tributosFederaisRetencoes": {
            "cstPisCofins": cst_pc or "-",
            "vBCPisCofins": v_bc_pc,
            "pAliqPis": p_pis,
            "vPIS": v_pis,
            "pAliqCofins": p_cof,
            "vCOFINS": v_cofins,
            "retencaoPisCofins": tp_ret_pc_map.get(tp_ret_pc, tp_ret_pc or "-"),
            "vRetIRRF": v_ret_irrf,
            "vRetCSLL": v_ret_csll,
            "vRetCP_INSS": v_ret_cp,
        },
        "ibscbsDeclarado": {
            "cIndOp": c_ind_op,
            "cst": cst,
            "cClassTrib": c_class_trib,
            "vBC": _to_float(_text(nfse_ibscbs_val, ["vBC"])),
            "pIBSUF": _to_float(_text(nfse_ibscbs_val, ["uf", "pIBSUF"])),
            "pIBSMun": _to_float(_text(nfse_ibscbs_val, ["mun", "pIBSMun"])),
            "pCBS": _to_float(_text(nfse_ibscbs_val, ["fed", "pCBS"])),
            "vIBSUF": _to_float(_text(nfse_tot_cibs, ["gIBS", "gIBSUFTot", "vIBSUF"])),
            "vIBSMun": _to_float(_text(nfse_tot_cibs, ["gIBS", "gIBSMunTot", "vIBSMun"])),
            "vIBS": _to_float(_text(nfse_tot_cibs, ["gIBS", "vIBSTot"])),
            "vCBS": _to_float(_text(nfse_tot_cibs, ["gCBS", "vCBS"])),
            "vTotNF": _to_float(_text(nfse_tot_cibs, ["vTotNF"])),
        },
    }

    return {
        "documento": "NFS-e",
        "tpDoc": "91",
        "CRT": "1" if op_simp_nac in ("2", "3") else "3",
        "opSimpNac": op_simp_nac,
        "regApTribSN": reg_ap_trib_sn,
        "regApIBSCBSSN": reg_ap_ibscbs_sn,
        "tribISSQN": trib_issqn_cod or "1",
        "tpRetISSQN": tp_ret_iss_cod or "1",
        "dhFatoGerador": dh_emi or "2026-06-15T10:00:00-03:00",
        "municipio": int(c_mun) if c_mun.isdigit() else 3525904,
        "uf": "SP",
        "cIndOp": c_ind_op,
        "itens": [
            {
                "numero": 1,
                "tipo": "servico",
                "ncm": "",
                "nbs": c_nbs,
                "cst": cst,
                "cClassTrib": c_class_trib,
                "cAtivSN": c_ativ_sn,
                "baseCalculo": max(0.0, round(v_serv - v_desc_incond - v_issqn - v_pis - v_cofins, 2)),
                "quantidade": 1.0,
                "unidade": "UN",
            }
        ],
        "baseUnificadaSugestao": {
            "ano": int((dh_emi or "2026")[:4]) if (dh_emi or "2026")[:4].isdigit() else 2026,
            "tpDoc": "91",
            "natureza": "servico",
            "opSimpNac": op_simp_nac,
            "vProd": v_serv,
            "vDesc": v_desc_incond,
            "vFrete": 0.0,
            "vOutro": 0.0,
            "vICMS": 0.0,
            "vPIS": v_pis,
            "vCOFINS": v_cofins,
            "vISSQN": v_issqn,
        },
        "resumoFiscal": resumo_fiscal,
    }
