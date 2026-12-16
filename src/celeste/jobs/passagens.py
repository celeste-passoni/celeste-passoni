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


def retentar_bloqueios(url_orquestrador: str, db=None, mz=None, agora: Optional[datetime] = None, dry_run: bool = False,
                       espera_minutos: float = 3, limite_horas: float = 12, max_tentativas: int = 8) -> dict:
    """16/12/2026 (caso final 1910): a Celeste não conseguiu trazer o atendimento para o setor dela por ERRO do MarketZap (HTTP 500)
    e o lead ficou sem resposta. A conversa fica com `mktzap_retentar`; aqui ela é chamada de novo (/responder), desde que o lead
    continue esperando: última mensagem dele, atendimento aberto, ninguém da equipe respondeu nem está de responsável."""
    import requests
    from google.auth.transport.requests import Request as GRequest
    from google.oauth2 import id_token

    agora = agora or datetime.now(timezone.utc)
    db = db or firestore.Client(project=config.PROJETO_GCP)
    resumo = {"pendentes": 0, "chamados": 0, "desistiu": 0, "erros": 0}
    tok = None
    for doc in db.collection("conversas").where(filter=firestore.FieldFilter("mktzap_retentar", "==", True)).stream():
        conv = doc.to_dict() or {}
        resumo["pendentes"] += 1
        em = conv.get("mktzap_bloqueio_em")
        if em and agora - em < timedelta(minutes=espera_minutos):
            continue   # acabou de falhar: espera a próxima rodada
        try:
            desistir = (not conv.get("aberta", True) or conv.get("modo", "ia") != "ia" or (conv.get("ultima") or {}).get("direcao") != "lead"
                        or not em or agora - em > timedelta(hours=limite_horas) or int(conv.get("mktzap_retentativas") or 0) >= max_tentativas
                        or not conv.get("mktzap_contact_id"))
            if not desistir:
                mz = mz or canal.CanalMktZap({}).mz
                h = canal.atendimento_aberto(mz.atendimentos(contact_id=conv["mktzap_contact_id"]), canal.cfg()["canal_id"])
                celeste = canal.usuario_celeste()
                dono = int(h.get("operator_assigned_id") or 0) if h else 0
                desistir = h is None or bool(h.get("first_operator_answer_at")) or (dono and dono != celeste)   # a equipe já pegou
            if desistir:
                resumo["desistiu"] += 1
                if not dry_run:
                    doc.reference.set({"mktzap_retentar": False}, merge=True)
                continue
            resumo["chamados"] += 1
            if dry_run:
                continue
            versao = agora.isoformat()
            doc.reference.set({"debounce_versao": versao, "pendente_resposta": True}, merge=True)
            tok = tok or id_token.fetch_id_token(GRequest(), url_orquestrador)
            requests.post(f"{url_orquestrador}/responder", json={"conversa_id": doc.id, "versao": versao},
                          headers={"Authorization": f"Bearer {tok}"}, timeout=300)
            log.warning("conversa %s: nova tentativa de trazer o atendimento para a Celeste", doc.id)
        except Exception as e:   # noqa: BLE001
            resumo["erros"] += 1
            log.error("nova tentativa da conversa %s falhou: %s", doc.id, str(e)[:200])
    return resumo


def fechar_agendados(db=None, agora: Optional[datetime] = None, dry_run: bool = False) -> dict:
    """16/12/2026 (clínica): consulta marcada pela Celeste → o atendimento fecha no MarketZap como "Sucesso" (`mktzap.finalizar_agendado`).
    Não fecha na hora da marcação: depois dela a Celeste ainda pede os dados do cadastro e tira dúvidas. Fecha quando a conversa
    está parada há `silencio_horas` e o lead não deve o cadastro (ou a janela de 24 h já acabou, e o lembrete em texto nem sairia).
    Os lembretes da consulta saem por template e abrem atendimento novo. Só fecha o que está no setor da Celeste, com ela ou sem ninguém."""
    from celeste.ferramentas.mktzap import MktZapErro
    from celeste.orquestrador import lembretes_texto

    f = (config.parametros().get("mktzap") or {}).get("finalizar_agendado") or {}
    resumo = {"conferidos": 0, "fechados": 0, "sem_atendimento": 0, "erros": 0}
    if not f.get("ativo") or not f.get("status_id") or not f.get("usuario_id"):
        return resumo
    agora = agora or datetime.now(timezone.utc)
    db = db or firestore.Client(project=config.PROJETO_GCP)
    silencio = timedelta(hours=float(f.get("silencio_horas", 2)))
    for doc in db.collection("conversas").where(filter=firestore.FieldFilter("status", "==", "Agendado")).stream():
        conv = doc.to_dict() or {}
        if conv.get("canal") != "mktzap" or conv.get("modo", "ia") != "ia" or conv.get("teste"):
            continue
        ultima = max([x for x in (conv.get("ultima_msg_lead_em"), conv.get("ultima_msg_celeste_em")) if x] or [None], default=None)
        feito = conv.get("mktzap_agendado_conferido_em")
        if not ultima or agora - ultima < silencio or (feito and feito >= ultima):
            continue
        janela = conv.get("janela_24h_ate")
        if janela and janela > agora and lembretes_texto.etapa(conv) == "cadastro":
            continue   # devendo os dados do cadastro: a Celeste ainda cobra por texto neste atendimento
        resumo["conferidos"] += 1
        if dry_run:
            continue
        conv["id"] = doc.id
        try:
            r = canal.para_conversa(conv).finalizar(conv.get("wa_id") or conv["contato"], int(f["status_id"]), int(f["usuario_id"]))
            resumo["fechados"] += 1
            doc.reference.set({"mktzap_agendado_conferido_em": agora, "mktzap_finalizado_em": agora, "mktzap_finalizado_status_id": r["status_id"]}, merge=True)
            doc.reference.collection("mensagens").document(f"mktzap-finalizado-{int(agora.timestamp())}").set({
                "direcao": "sistema", "tipo": "finalizacao", "texto": f"[atendimento {r['protocolo']} finalizado no MarketZap: consulta agendada (Sucesso)]",
                "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
        except MktZapErro as e:   # sem atendimento aberto, ou aberto com a equipe: nada a fechar; não confere de novo até a conversa andar
            if "sem atendimento aberto" not in str(e) and "não é da Celeste" not in str(e):
                resumo["erros"] += 1   # erro do MarketZap: tenta na próxima rodada
                log.error("fechamento do agendado (conversa %s) falhou: %s", doc.id, str(e)[:200])
                continue
            resumo["sem_atendimento"] += 1
            doc.reference.set({"mktzap_agendado_conferido_em": agora, "mktzap_agendado_conferido_nota": str(e)[:120]}, merge=True)
        except Exception as e:   # noqa: BLE001  (erro do MarketZap: tenta na próxima rodada)
            resumo["erros"] += 1
            log.error("fechamento do agendado (conversa %s) falhou: %s", doc.id, str(e)[:200])
    return resumo
