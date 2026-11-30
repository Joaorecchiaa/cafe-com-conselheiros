# -*- coding: utf-8 -*-
"""CAFÉ COM CONSELHEIRO — painel Vercel ligado à CRN. Rotas: /api/dados e /crn-versao."""
import io
import os

# ── CRN: baixada do GitHub quando o painel liga ───────────────
# A Vercel não repassa o token para o instalador do build, então a CRN não entra pelo
# requirements.txt. O painel baixa a versão atual da main (com o token, que em tempo de
# execução funciona) e carrega. Cada vez que o painel liga, pega as regras mais recentes.
# No computador, se a crn já estiver instalada (instalar.bat), usa a instalada.
def _carregar_crn():
    import importlib.util
    import shutil
    import sys
    import tarfile
    import tempfile
    if importlib.util.find_spec("crn") is not None:
        return None
    import requests
    token = (os.environ.get("CRN_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("CRN_GITHUB_TOKEN não está nas Environment Variables da Vercel.")
    r = requests.get("https://api.github.com/repos/negocios87-sketch/CRN/tarball/main",
                     headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                     timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"Não consegui baixar a CRN do GitHub (HTTP {r.status_code}). Confira o CRN_GITHUB_TOKEN.")
    base = tempfile.mkdtemp(prefix="crn_")
    with tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz") as tar:
        tar.extractall(base, filter="data")
    raiz = os.path.join(base, os.listdir(base)[0])          # negocios87-sketch-CRN-<commit>
    destino = os.path.join(base, "pacote", "crn")
    shutil.copytree(os.path.join(raiz, "lib"), destino)     # mesmo mapa do pyproject da CRN
    shutil.copytree(os.path.join(raiz, "config"), os.path.join(destino, "config"))
    sys.path.insert(0, os.path.join(base, "pacote"))
    return os.path.basename(raiz).rsplit("-", 1)[-1][:7]   # commit que entrou

_COMMIT_CRN = _carregar_crn()

import crn
if _COMMIT_CRN:
    crn.versao = lambda: _COMMIT_CRN                        # carimbo mostra o commit carregado


# ══════════════════════════════════════════════════════════════
# Painel CAFÉ COM CONSELHEIRO
# ══════════════════════════════════════════════════════════════
# Regras OFICIAIS da CRN usadas (não reimplementadas aqui):
#   R0 fuso (crn.base.fuso) · R3 moeda · R4 cortesia · G1 ganho automático
#   M8 deal perdido / M9 deal aberto (status do lead) · M2 faturamento bruto e c/ multiplicador
#
# Regras DESTE PAINEL (não estão na CRN, decididas com o João em 27/11/2026):
#   P-CC1  Lead do Café = negócio com etiqueta que começa com "CAFE-".
#          Etiqueta nova com esse prefixo entra sozinha.
#   P-CC2  Data do Café = data no nome da etiqueta (CAFE-DDMMAA). Sufixo (-V2...) fica na mesma data.
#   P-CC3  Busca: negócios alterados desde 7 dias antes do Café mais antigo, ficando só os
#          que têm etiqueta CAFE-. Pôr etiqueta altera o negócio, então nenhum etiquetado fica de fora.
#   P-CC4  Custo = R$ 0,62 por lead POR ETIQUETA (lead com 2 etiquetas CAFE- custa 2 × 0,62).
#   P-CC5  Venda do Café = ganho (regras CRN) com data de ganho ≥ data do Café da etiqueta.
#          Ganho anterior ao Café aparece como "Já era ganho antes".
#   P-CC6  ROI = (receita − custo) ÷ custo, número com 2 casas, sem "%". Calculado no bruto
#          e no c/ multiplicador. No total, a receita conta cada negócio uma vez só.
# ══════════════════════════════════════════════════════════════
import json
import re
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from crn.base import pipedrive
from crn.base.config import campo
from crn.base.fuso import TZ_BR, UTC, agora_brasil, data_brasil
from crn.base.texto import cf, dono_id, numero
from crn.regras.g1_ganho_automatico import eh_automatico
from crn.regras.m9_deal_aberto import abertos
from crn.regras.r3_moeda import em_brl
from crn.regras.r4_cortesia import eh_cortesia
from crn.regras.g2_produto import produto
from crn.regras.g5_parcelas import parcelas

PREFIXO = "CAFE-"
# Etiquetas do Café que NÃO seguem o padrão CAFE-DDMMAA: nome exato → data do Café (AAAA-MM-DD).
# Ex.: {"CONSELHEIRO ESPECIAL": "2026-12-09"}
ETIQUETAS_EXTRAS = {}
CUSTO_LEAD = 0.62
FOLGA_DIAS = 7
CACHE_SEG = 600
_cache = {"ts": 0, "dados": None}

_RE_DATA = re.compile(r"^CAFE-(\d{2})(\d{2})(\d{2})", re.I)


def _data_da_etiqueta(nome: str) -> date | None:
    m = _RE_DATA.match(nome.strip())
    if not m:
        return None
    dd, mm, aa = (int(x) for x in m.groups())
    try:
        return date(2000 + aa, mm, dd)
    except ValueError:
        return None


def _etiquetas_cafe() -> dict:
    """id (int) → {nome, data}. P-CC1 e P-CC2."""
    out = {}
    extras = {k.strip().upper(): v for k, v in ETIQUETAS_EXTRAS.items()}
    for i, nome in pipedrive.opcoes_campo("label").items():
        n = nome.strip()
        if n.upper().startswith(PREFIXO):
            out[int(i)] = {"nome": n, "data": _data_da_etiqueta(n)}
        elif n.upper() in extras:
            out[int(i)] = {"nome": n, "data": date.fromisoformat(extras[n.upper()])}
    return out


def _uid(v):
    if isinstance(v, dict):
        v = v.get("id", v.get("value"))
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _ids_etiquetas(deal: dict) -> list[int]:
    v = deal.get("label_ids")
    if v is None:  # v1 traz "label" como texto "1,2"
        v = str(deal.get("label") or "").split(",")
    out = []
    for x in v or []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            pass
    return out


def _r(v: float) -> float:
    return round(v, 2)


def _roi(receita: float, custo: float):
    return _r((receita - custo) / custo) if custo else None


def montar() -> dict:
    etqs = _etiquetas_cafe()
    if not etqs:
        return {"erro": f"Nenhuma etiqueta começando com {PREFIXO} no Pipedrive."}

    datas = [e["data"] for e in etqs.values() if e["data"]]
    inicio = (min(datas) if datas else agora_brasil().date() - timedelta(days=90)) - timedelta(days=FOLGA_DIAS)
    desde_utc = datetime(inicio.year, inicio.month, inicio.day, tzinfo=TZ_BR).astimezone(UTC)

    # P-CC3 — busca (só GET)
    brutos = pipedrive.deals(updated_since=desde_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                             custom_fields=",".join(campo(c) for c in (
                                 "multiplicador", "produto", "nome_produto", "parcelas", "parcelas_lista", "qualificador")))
    deals = [d for d in brutos if set(_ids_etiquetas(d)) & etqs.keys()]

    usuarios = pipedrive.usuarios()
    op_produto = pipedrive.opcoes_campo(campo("nome_produto"))
    op_parcelas = pipedrive.opcoes_campo(campo("parcelas_lista"))
    vendas_det = {}
    etapas = pipedrive.etapas()
    funis = pipedrive.funis()

    linhas, vendas_total, ids_venda_total = {}, [], set()
    for eid, e in etqs.items():
        linhas[eid] = {"id": eid, "etiqueta": e["nome"],
                       "data": e["data"].isoformat() if e["data"] else None,
                       "leads": 0, "vendas": 0, "receita_bruta": 0.0, "receita_mult": 0.0,
                       "abertos": 0, "perdidos": 0, "ganho_antes": 0, "fora_total": 0,
                       "por_etapa": {}, "por_motivo": {}, "lista": []}

    abertos_ids = {d["id"] for d in abertos(deals)}

    for d in deals:
        won = data_brasil(d.get("won_time"))
        lost = data_brasil(d.get("lost_time"))
        dono = usuarios.get(dono_id(d), "—")
        funil = funis.get(d.get("pipeline_id"), "—")
        etapa = etapas.get(d.get("stage_id"), "—")
        bruto = numero(d.get("value"))
        mult = numero(cf(d, campo("multiplicador")))
        prod = produto(d, op_produto) or "—"
        parc = parcelas(d, op_parcelas)
        sdr = usuarios.get(_uid(cf(d, campo("qualificador"))), "—")
        motivo = ((d.get("lost_reason") or "").strip() or "Sem motivo") if d.get("status") == "lost" else ""
        for eid in _ids_etiquetas(d):
            if eid not in etqs:
                continue
            L = linhas[eid]
            dcafe = etqs[eid]["data"]
            L["leads"] += 1
            situacao = ""
            if d.get("status") == "won":
                if dcafe and won and won < dcafe:
                    situacao = "Já era ganho antes"
                    L["ganho_antes"] += 1
                elif eh_cortesia(d):
                    situacao = "Cortesia (R4)"
                    L["fora_total"] += 1
                elif eh_automatico(d, usuarios):
                    situacao = "Venda automática (G1)"
                    L["fora_total"] += 1
                elif not em_brl(d):
                    situacao = f"Venda em {d.get('currency')} (R3)"
                    L["fora_total"] += 1
                else:
                    situacao = "Venda"
                    L["vendas"] += 1
                    L["receita_bruta"] += bruto
                    L["receita_mult"] += mult
                    v = vendas_det.setdefault(d["id"], {
                        "id": d["id"], "titulo": d.get("title") or "", "etiquetas": [], "data_cafe": None,
                        "ganho": won.isoformat() if won else None, "dias": None, "closer": dono, "sdr": sdr,
                        "produto": prod, "parcelas": parc, "funil": funil, "bruto": _r(bruto), "mult": _r(mult)})
                    v["etiquetas"].append(etqs[eid]["nome"])
                    if dcafe and (v["data_cafe"] is None or dcafe.isoformat() < v["data_cafe"]):
                        v["data_cafe"] = dcafe.isoformat()
                        v["dias"] = (won - dcafe).days if won else None
                    if d["id"] not in ids_venda_total:
                        ids_venda_total.add(d["id"])
                        vendas_total.append((bruto, mult))
            elif d["id"] in abertos_ids:
                situacao = "Aberto"
                L["abertos"] += 1
                k = f"{funil} · {etapa}"
                L["por_etapa"][k] = L["por_etapa"].get(k, 0) + 1
            elif d.get("status") == "lost":
                situacao = "Perdido"
                L["perdidos"] += 1
                L["por_motivo"][motivo] = L["por_motivo"].get(motivo, 0) + 1
            L["lista"].append({
                "id": d["id"], "titulo": d.get("title") or "", "dono": dono, "sdr": sdr, "funil": funil, "motivo": motivo,
                "produto": prod if d.get("status") == "won" else "", "parcelas": parc if d.get("status") == "won" else None,
                "dias": (won - dcafe).days if (won and dcafe and d.get("status") == "won") else None,
                "etapa": etapa, "situacao": situacao, "bruto": _r(bruto), "mult": _r(mult),
                "ganho": won.isoformat() if won else None, "perda": lost.isoformat() if lost else None,
            })

    tabela = []
    for L in sorted(linhas.values(), key=lambda x: (x["data"] or "", x["etiqueta"]), reverse=True):
        custo = L["leads"] * CUSTO_LEAD
        L["custo"] = _r(custo)
        L["receita_bruta"] = _r(L["receita_bruta"])
        L["receita_mult"] = _r(L["receita_mult"])
        L["roi_bruto"] = _roi(L["receita_bruta"], custo)
        L["roi_mult"] = _roi(L["receita_mult"], custo)
        L["conversao"] = _r(100 * L["vendas"] / L["leads"]) if L["leads"] else None
        L["por_etapa"] = sorted(L["por_etapa"].items(), key=lambda x: -x[1])
        L["por_motivo"] = sorted(L["por_motivo"].items(), key=lambda x: -x[1])
        L["lista"].sort(key=lambda x: (x["situacao"] != "Venda", x["situacao"], x["titulo"]))
        tabela.append(L)

    custo_total = sum(L["custo"] for L in tabela)
    rb = sum(b for b, _ in vendas_total)
    rm = sum(m for _, m in vendas_total)
    total = {
        "leads_unicos": len(deals),
        "etiquetagens": sum(L["leads"] for L in tabela),
        "vendas": len(vendas_total),
        "receita_bruta": _r(rb), "receita_mult": _r(rm),
        "custo": _r(custo_total),
        "roi_bruto": _roi(rb, custo_total), "roi_mult": _roi(rm, custo_total),
        "abertos": sum(1 for d in deals if d["id"] in abertos_ids),
        "perdidos": sum(1 for d in deals if d.get("status") == "lost"),
    }
    agora = agora_brasil()
    return {
        "painel": "CAFÉ COM CONSELHEIRO",
        "crn": crn.versao(),
        "atualizado": agora.strftime("%d/%m/%Y %H:%M"),
        "busca_desde": inicio.strftime("%d/%m/%Y"),
        "custo_lead": CUSTO_LEAD,
        "total": total,
        "etiquetas": tabela,
        "vendas": sorted(vendas_det.values(),
                         key=lambda x: x["ganho"] or "", reverse=True),
    }


def dados(forcar: bool = False) -> dict:
    if not forcar and _cache["dados"] and time.time() - _cache["ts"] < CACHE_SEG:
        return _cache["dados"]
    d = montar()
    _cache.update(ts=time.time(), dados=d)
    return d


class handler(BaseHTTPRequestHandler):
    def _json(self, codigo: int, corpo: dict):
        b = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if "crn-versao" in u.path or q.get("r") == ["versao"]:
            return self._json(200, {"versao": crn.versao()})
        try:
            return self._json(200, dados(forcar=q.get("forcar") == ["1"]))
        except Exception as e:  # mostra o erro no painel, sem token
            return self._json(500, {"erro": f"{type(e).__name__}: {e}"})
