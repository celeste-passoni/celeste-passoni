# -*- coding: utf-8 -*-
"""Conferência das passagens da Celeste para a equipe no MarketZap (14/12/2026, clínica).

Casos dos finais 1482, 4941 e 0580: a Celeste encaminhou, o MarketZap respondeu "sucesso", e dias depois o atendimento estava de volta
na caixinha dela, onde ninguém da equipe olha (12 mensagens sem resposta num deles). Aqui, a cada rodada, todo atendimento que ela
encaminhou e que estiver ABERTO no setor dela volta para o setor do motivo, sem responsável, e a conversa fica marcada para revisão.
Não envia mensagem a ninguém.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from google.cloud import firestore

from celeste.comum import config
from celeste.ferramentas import canal

log = logging.getLogger(__name__)


def conferir(db=None, mz=None, agora: Optional[datetime] = None, dias: int = 21, dry_run: bool = False) -> dict:
    c = canal.cfg()
    agora = agora or datetime.now(timezone.utc)
    db = db or firestore.Client(project=config.PROJETO_GCP)
    resumo = {"conferidos": 0, "no_lugar": 0, "devolvidos": 0, "encerrados": 0, "erros": 0, "detalhe": []}
    consulta = db.collection("conversas").where(filter=firestore.FieldFilter("mktzap_passado_em", ">=", agora - timedelta(days=dias)))
    for doc in consulta.stream():
        conv = doc.to_dict() or {}
        if conv.get("modo") != "humano" or conv.get("passagem_encerrada") or not conv.get("mktzap_history_id") or not conv.get("mktzap_contact_id"):
            continue   # voltou para a Celeste de propósito (modo ia) ou o atendimento já foi fechado
        resumo["conferidos"] += 1
        try:
            mz = mz or canal.CanalMktZap({}).mz
            h = next((a for a in mz.atendimentos(contact_id=conv["mktzap_contact_id"], criados_desde=agora - timedelta(days=90))
                      if a.get("id") == conv["mktzap_history_id"]), None)
            if h is None or h.get("closed_at"):
                resumo["encerrados"] += 1
                if not dry_run:
                    doc.reference.set({"passagem_encerrada": True}, merge=True)
                continue
            if int(h.get("sector_id") or 0) != int(c["setor_celeste_id"]):
                celeste = canal.usuario_celeste()
                if celeste and int(h.get("operator_assigned_id") or 0) == celeste:
                    # 14/12/2026 (clínica): fora da caixinha dela, a Celeste nunca fica de responsável
                    resumo["responsavel_retirado"] = resumo.get("responsavel_retirado", 0) + 1
                    log.warning("passagem %s (conversa %s) no setor %s ainda com a Celeste de responsável; retirada", h.get("protocol"), doc.id, h.get("sector_id"))
                    if not dry_run:
                        mz.tirar_do_automatico(h["protocol"])
                    continue
                resumo["no_lugar"] += 1
                continue
            setor = canal.setor_da_passagem(conv.get("motivo_encaminhamento"))
            resumo["devolvidos"] += 1
            resumo["detalhe"].append({"final": str(conv.get("contato"))[-4:], "protocolo": h.get("protocol"), "setor": setor})
            log.warning("passagem %s (conversa %s) estava de volta no setor da Celeste; devolvida ao setor %s", h.get("protocol"), doc.id, setor)
            if dry_run:
                continue
            mz.mudar_setor(h["protocol"], setor)
            mz.tirar_do_automatico(h["protocol"])
            doc.reference.set({"mktzap_setor_id": setor, "passagem_refeita_em": agora, "passagem_refeita_vezes": firestore.Increment(1),
                               "revisar": True, "revisar_motivo": f"o atendimento encaminhado voltou para a caixinha da Celeste; devolvido ao setor {setor} "
                                                                  f"em {agora.astimezone(ZoneInfo(config.FUSO)).strftime('%d/%m %H:%M')}"},
                              merge=True)
        except Exception as e:   # noqa: BLE001  (um atendimento com erro não impede os outros)
            resumo["erros"] += 1
            log.error("conferência da passagem da conversa %s falhou: %s", doc.id, str(e)[:200])
    return resumo
