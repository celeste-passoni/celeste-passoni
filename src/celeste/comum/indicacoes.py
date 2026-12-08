# -*- coding: utf-8 -*-
"""Contato indicado por um lead (08/12/2026, pedido da clínica).

Caso real: a mãe conversou com a Celeste sobre o cabelo da filha e disse que ia passar o contato para a filha agendar sozinha. Sem
esta regra, a filha cairia na recepção como contato novo, sem o histórico. Agora a Celeste pede o nome e o WhatsApp da pessoa e chama
`registrar_indicacao`; o número fica em `indicacoes/{celular}`. Quando essa pessoa escreve (número oficial ou atual), o gateway abre a
conversa dela na frente da Celeste, com o resumo do caso, e o atendimento vem para o setor da Celeste. A Celeste nunca escreve
primeiro para o número indicado: só responde quando a pessoa chama.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from celeste.comum import telefones

COLECAO = "indicacoes"
VALIDADE_DIAS = 60   # depois disso, quem escreve é tratado como contato novo (a indicação fica só no histórico)


def normalizar(numero: str) -> Optional[str]:
    """Celular brasileiro no formato da base (55 + DDD + número). None se não der para ser um celular."""
    d = re.sub(r"\D", "", numero or "")
    if len(d) in (10, 11):
        d = "55" + d
    if not (d.startswith("55") and len(d) in (12, 13)):
        return None
    return d


def registrar(db, conversa: dict, whatsapp: str, nome: str, relacao: str, resumo: str,
              agora: Optional[datetime] = None) -> dict:
    """Grava a indicação. Erro (ValueError) se o número não for um celular ou for o próprio número do lead."""
    agora = agora or datetime.now(timezone.utc)
    tel = normalizar(whatsapp)
    if tel is None:
        raise ValueError("número de WhatsApp inválido; peça para conferir com DDD")
    if any(telefones.mesmo_celular(tel, n) for n in (conversa.get("contato"), conversa.get("wa_id")) if n):
        raise ValueError("é o mesmo número desta conversa; não precisa registrar")
    dados = {"telefone": tel, "nome": " ".join((nome or "").split())[:60], "relacao": " ".join((relacao or "").split())[:40],
             "resumo": " ".join((resumo or "").split())[:1500],
             "indicado_por": {"conversa_id": conversa.get("id"), "contato": conversa.get("contato"),
                              "nome": conversa.get("nome_tratamento") or conversa.get("nome"), "canal": conversa.get("canal") or "meta"},
             "criado_em": agora, "valida_ate": agora + timedelta(days=VALIDADE_DIAS), "usada": False}
    db.collection(COLECAO).document(tel).set(dados)
    return dados


def ativa(db, numeros: list[str], agora: Optional[datetime] = None) -> Optional[tuple[str, dict]]:
    """Indicação ainda não usada e dentro da validade para algum destes números (com e sem o 9º dígito)."""
    agora = agora or datetime.now(timezone.utc)
    for n in numeros:
        doc = db.collection(COLECAO).document(n).get()
        if not doc.exists:
            continue
        d = doc.to_dict() or {}
        ate = d.get("valida_ate")
        if not d.get("usada") and (ate is None or ate > agora):
            return n, d
    return None


def campos_conversa(d: dict) -> dict:
    """O que a conversa da pessoa indicada guarda da indicação (vai para o contexto do modelo e para o painel)."""
    return {"origem": "indicacao", "indicado_por": d.get("indicado_por") or {}, "indicacao_nome": d.get("nome"),
            "indicacao_relacao": d.get("relacao"), "indicacao_resumo": d.get("resumo")}


def marcar_usada(db, numero: str, conversa_id: str, agora: Optional[datetime] = None) -> None:
    db.collection(COLECAO).document(numero).set({"usada": True, "usada_em": agora or datetime.now(timezone.utc),
                                                 "conversa_id": conversa_id}, merge=True)
