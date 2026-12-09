# -*- coding: utf-8 -*-
"""Cadastro simplificado (09/12/2026, teste pedido pela clínica): no pré-cadastro a Celeste pede só nome completo e CPF.
O celular é o do WhatsApp/MarketZap da conversa; nascimento, e-mail, "encaminhado por" e endereço vêm de `cadastro_generico`,
e a recepção completa no dia da consulta. Vale para os contatos de `cadastro_minimo.contatos` (lista vazia = todos os leads)."""
from __future__ import annotations

from celeste.comum import config


def ativo_para(conversa: dict) -> bool:
    c = config.parametros().get("cadastro_minimo") or {}
    if not c.get("ativo"):
        return False
    contatos = {str(x) for x in (c.get("contatos") or [])}
    return not contatos or str(conversa.get("contato") or "") in contatos


def completar(dados: dict) -> dict:
    """Preenche com os genéricos da clínica só os campos que vieram vazios (o CPF e o nome continuam os do lead)."""
    g = config.parametros().get("cadastro_generico") or {}
    padrao = {"nascimento": g.get("nascimento", ""), "email": g.get("email", ""), "como_conheceu": g.get("indicado", ""),
              "cep": g.get("cep", ""), "numero": g.get("numero", ""), "complemento": g.get("complemento", "")}
    return {**dados, **{k: v for k, v in padrao.items() if not str(dados.get(k) or "").strip()}}
