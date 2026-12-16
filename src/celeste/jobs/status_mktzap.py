# -*- coding: utf-8 -*-
"""Status de entrega dos templates enviados pelo número oficial (MarketZap).

09/12/2026 (clínica): o envio pelo MarketZap não devolve o wamid da Meta e o webhook de status do número oficial não é
gravado, então os templates da Celeste ficavam sem status e o funil os contava como "não entregues" (T1 caiu para 40%).
A API do MarketZap informa o status de cada mensagem do atendimento (`message_status`: Enviado, Entregue, Lido, Erro).
Este passo, rodado pelo espelho antes de copiar `status_entrega` para o BigQuery, acha no atendimento a mensagem HSM de
cada template recente da Celeste (pelo horário do envio) e grava o status em `status_entrega/{wamid}` com o MESMO id
que o funil já usa (`mktzap-...`). Status final (lido ou erro) não é consultado de novo.
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger(__name__)

STATUS = {"Lido": "read", "Entregue": "delivered", "Enviado": "sent", "Erro": "failed"}
# 16/12/2026: o MarketZap devolve só o texto do erro; a esteira decide pelo código da Meta (`disparos.falhas_que_param_esteira`)
CODIGOS = {"a meta optou por não enviar": 131049, "mensagem não entregue": 131026,
           "optou por não receber mais mensagens de marketing": 131050, "parte de um experimento": 130472}


def codigo_do_erro(titulo: Optional[str]) -> Optional[int]:
    t = (titulo or "").lower()
    return next((c for trecho, c in CODIGOS.items() if trecho in t), None)
FINAIS = {"read", "failed"}
TOLERANCIA = timedelta(minutes=15)   # entre a hora gravada no envio e a mensagem HSM no MarketZap


def _dt(v) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _metadata(m: dict) -> dict:
    md = m.get("metadata")
    if isinstance(md, dict):
        return md
    try:
        return json.loads(md) if md else {}
    except (TypeError, ValueError):
        return {}


def mensagens_hsm(mensagens: list[dict]) -> list[dict]:
    """Mensagens de template (HSM) enviadas pela clínica, com hora, status e wamid da Meta."""
    saida = []
    for m in mensagens:
        md = _metadata(m)
        if "hsm" not in md or not (m.get("sent_by_operator") or m.get("sent_by_auto")):
            continue
        em = _dt(m.get("created_at") or m.get("received_at"))
        if em is not None:
            saida.append({"id": m.get("id"), "em": em, "status": m.get("message_status"),
                          "erro": m.get("message_status_failed_reason"), "meta_wamid": md.get("message_id"),
                          "atualizado_em": _dt(m.get("updated_at"))})
    return saida


def casar(envios: list[dict], hsm: list[dict]) -> dict[str, dict]:
    """Para cada envio (wamid, em) acha a mensagem HSM mais próxima no tempo (até TOLERANCIA), sem repetir mensagem.
    Devolve wamid → {status (read|delivered|sent|failed), erro, meta_wamid, em}. Mensagem sem status fica de fora."""
    usados: set = set()
    saida: dict[str, dict] = {}
    for e in sorted(envios, key=lambda x: x["em"]):
        cands = [h for h in hsm if h["id"] not in usados and abs(h["em"] - e["em"]) <= TOLERANCIA]
        if not cands:
            continue
        h = min(cands, key=lambda h: abs(h["em"] - e["em"]))
        usados.add(h["id"])
        st = STATUS.get(h["status"] or "")
        if st:
            saida[e["wamid"]] = {"status": st, "erro": h["erro"], "meta_wamid": h["meta_wamid"],
                                 "em": h["atualizado_em"] or h["em"]}
    return saida


def _envios_pendentes(db, lead: dict, desde: datetime) -> list[dict]:
    envios = []
    for t in lead.get("templates_enviados") or []:
        w, em = str(t.get("wamid") or ""), _dt(t.get("em"))
        if not w.startswith("mktzap-") or em is None or em < desde:
            continue
        atual = db.collection("status_entrega").document(w).get().to_dict() or {}
        if atual.get("status") not in FINAIS:
            envios.append({"wamid": w, "em": em})
    return envios


def _um_lead(db, mz, celular: str, lead: dict, desde: datetime) -> tuple[int, int]:
    envios = _envios_pendentes(db, lead, desde)
    if not envios:
        return 0, 0
    historicos = {c.to_dict().get("mktzap_history_id") for c in db.collection("conversas").where("contato", "==", celular).stream()}
    historicos |= {lead.get("mktzap_history_id")}
    hsm: list[dict] = []
    for h in {x for x in historicos if x}:
        hsm.extend(mensagens_hsm(mz.mensagens(int(h), desde=desde - timedelta(hours=1))))
    achados = casar(envios, hsm)
    for w, s in achados.items():
        erros = [{"title": s["erro"], "code": codigo_do_erro(s["erro"])}] if s["erro"] else None
        db.collection("status_entrega").document(w).set({
            "para": celular, "status": s["status"], "erros": erros, "em": s["em"], "origem": "mktzap",
            "meta_wamid": s["meta_wamid"]}, merge=True)
    return len(envios), len(achados)


def atualizar(db, mz=None, agora: Optional[datetime] = None, dias: int = 3, paralelo: int = 8) -> dict:
    """Atualiza o status dos templates enviados pelo MarketZap nos últimos `dias`. Devolve um resumo."""
    if mz is None:
        from celeste.ferramentas.mktzap import MktZap
        mz = MktZap()
    agora = agora or datetime.now(timezone.utc)
    desde = agora - timedelta(days=dias)
    leads = [(d.id, d.to_dict() or {}) for d in db.collection("leads").where("ultimo_template_em", ">=", desde).stream()]
    resumo = {"leads": len(leads), "envios_sem_status_final": 0, "status_gravados": 0, "erros": 0}

    def tarefa(item):
        try:
            return _um_lead(db, mz, item[0], item[1], desde)
        except Exception as e:   # noqa: BLE001  (um lead com problema não para os outros)
            log.warning("status MarketZap do lead %s: %s", item[0][-4:], e)
            return None

    with ThreadPoolExecutor(max_workers=paralelo) as ex:
        for r in ex.map(tarefa, leads):
            if r is None:
                resumo["erros"] += 1
            else:
                resumo["envios_sem_status_final"] += r[0]
                resumo["status_gravados"] += r[1]
    log.info("status MarketZap: %s", resumo)
    return resumo
