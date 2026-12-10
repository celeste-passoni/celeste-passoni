# -*- coding: utf-8 -*-
"""Cadastro simplificado (09/12/2026, teste pedido pela clínica; 10/12/2026 para todos os leads): no pré-cadastro a Celeste pede só
nome completo (sem abreviação), celular e CPF e/ou passaporte (estrangeiro). Sem celular informado, vale o do WhatsApp/MarketZap da conversa; nascimento, e-mail, "encaminhado por" e endereço vêm de `cadastro_generico`,
e a recepção completa no dia da consulta. Vale para os contatos de `cadastro_minimo.contatos` (lista vazia = todos os leads)."""
from __future__ import annotations

import re

from celeste.comum import config


def ativo_para(conversa: dict) -> bool:
    c = config.parametros().get("cadastro_minimo") or {}
    if not c.get("ativo"):
        return False
    contatos = {str(x) for x in (c.get("contatos") or [])}
    return not contatos or str(conversa.get("contato") or "") in contatos


def so_digitos(x) -> str:
    return re.sub(r"\D", "", str(x or ""))


def celular(dados: dict, telefone_conversa: str) -> str:
    """Celular informado pelo lead (com DDD, com ou sem 55); sem ele ou inválido, o da conversa."""
    d = so_digitos(dados.get("celular"))
    if d.startswith("55") and len(d) in (12, 13):
        d = d[2:]
    return d if len(d) in (10, 11) else telefone_conversa


def tem_celular(conversa: dict) -> bool:
    """10/12/2026 (clínica): o celular vem do MarketZap/WhatsApp da conversa; a Celeste só pede se ele não estiver lá."""
    d = so_digitos(conversa.get("contato") or conversa.get("wa_id"))
    return (d.startswith("55") and len(d) in (12, 13)) or (not d.startswith("55") and 8 <= len(d) <= 15)


def passaporte(dados: dict) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", str(dados.get("passaporte") or "")).upper()


def completar(dados: dict) -> dict:
    """Preenche com os genéricos da clínica só os campos que vieram vazios (o CPF e o nome continuam os do lead)."""
    g = config.parametros().get("cadastro_generico") or {}
    padrao = {"nascimento": g.get("nascimento", ""), "email": g.get("email", ""), "como_conheceu": g.get("indicado", ""),
              "cep": g.get("cep", ""), "numero": g.get("numero", ""), "complemento": g.get("complemento", "")}
    return {**dados, **{k: v for k, v in padrao.items() if not str(dados.get(k) or "").strip()}}
