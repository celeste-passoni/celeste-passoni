# -*- coding: utf-8 -*-
"""Envio de UM template da Celeste pelo MarketZap para um número de TESTE (25/11/2026).

Só roda à mão e com OK do usuário (custo: um template na conta do número oficial; marketing ≈ US$ 0,06).
O número precisa estar em config/atendimento.numeros_teste: a conversa nasce como teste (TI Saúde simulado, fora da esteira).

    python -m celeste.jobs.mktzap_teste 5511999990000 --codigo T1 --nome Fulano            # só mostra o que faria
    python -m celeste.jobs.mktzap_teste 5511999990000 --codigo T1 --nome Fulano --enviar   # envia
    python -m celeste.jobs.mktzap_teste 5511999990000 --passagem --nome Fulano             # passagem recepção → Celeste: só mostra o que faria
    python -m celeste.jobs.mktzap_teste 5511999990000 --passagem --nome Fulano --enviar    # faz: triagem + template ou continuação
"""
from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from typing import Optional

from google.cloud import firestore

from celeste.comum import config
from celeste.ferramentas import canal
from celeste.jobs import disparos, passagem, templates_texto

log = logging.getLogger(__name__)


def enviar(numero: str, codigo: str = "T1", nome: Optional[str] = None, dry_run: bool = True, db=None, canal_mz=None,
           template: Optional[str] = None, parametros: Optional[list[str]] = None, mover_setor: bool = True) -> dict:
    """template/parametros: outro template já aprovado no número oficial (teste de 25/11/2026: os da Celeste ainda não existem lá).
    mover_setor=True (regra de 25/11/2026): o atendimento vai para o setor da Celeste e fica sem operador, como nos disparos."""
    d = config.parametros()["disparos"]
    nome_tpl = template or d["templates"][codigo]
    extras = disparos._extras_template(codigo, False)
    params = list(parametros) if parametros is not None else templates_texto.parametros(codigo, nome or "", **extras)
    plano = {"numero": numero, "codigo": codigo, "template": nome_tpl, "parametros": params, "setor": config.parametros()["mktzap"]["setor_celeste_id"]}
    db = db or firestore.Client(project=config.PROJETO_GCP)
    if numero not in disparos.numeros_teste(db):
        raise ValueError(f"{numero} não está em config/atendimento.numeros_teste; o envio de teste é só para números de teste")
    if dry_run:
        return {"dry_run": True, **plano}
    cz = canal_mz or canal.CanalMktZap({"contato": numero, "nome": nome}, mover_setor=mover_setor)
    texto = (cz.texto_do_template(nome_tpl, params) if template else None) or templates_texto.renderizar(codigo, nome or "", **extras)
    wamid = cz.enviar_template(numero, nome_tpl, params, imagem_cabecalho=None if template else templates_texto.TEMPLATES[codigo].get("imagem"))
    agora = datetime.now(timezone.utc)
    ref = None
    for c in db.collection("conversas").where("contato", "==", numero).where("aberta", "==", True).stream():
        if (c.to_dict() or {}).get("canal") == "mktzap":
            ref = c.reference
            break
    if ref is None:
        ref = db.collection("conversas").document()
        ref.set({"contato": numero, "nome": nome, "frente": "leads_perdidos", "modo": "ia", "aberta": True, "criado_em": agora,
                 "origem": "disparo", "teste": True, "primeira_msg_celeste_em": agora})
    ref.collection("mensagens").document(wamid).set({
        "direcao": "template", "tipo": "template", "template": nome_tpl, "codigo": codigo, "texto": texto,
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    campos = cz.campos_conversa()
    ref.set({"status": d["status_apos_template"][codigo], "template_origem": codigo, "ultimo_template_em": agora,
             "ultima": {"texto": f"[template {codigo}] " + texto[:120], "direcao": "template", "tipo": "template", "em": agora},
             **campos}, merge=True)
    return {"dry_run": False, "conversa_id": ref.id, **plano, **campos}


def passagem_teste(numero: str, nome: Optional[str] = None, executar: bool = False, db=None, canal_mz=None, cliente=None,
                   continuar=None) -> dict:
    """Ensaio da passagem recepção → Celeste com um número de TESTE (07/12/2026). Lê o atendimento ABERTO do número no MarketZap e
    a conversa dele, e mostra o que a rodada faria: esperar (conversa ao vivo), continuar pelo contexto (sem template) ou mandar o
    template de primeiro contato. Com executar=True, faz de verdade: triagem (modelo, frações de centavo) e depois o template
    (≈ US$ 0,007) ou a continuação pela Celeste (uma resposta do modelo de conversa). O TI Saúde não é consultado."""
    db = db or firestore.Client(project=config.PROJETO_GCP)
    if numero not in disparos.numeros_teste(db):
        raise ValueError(f"{numero} não está em config/atendimento.numeros_teste; o ensaio é só para números de teste")
    if canal.fora_do_teste(numero):
        raise ValueError(f"{numero} está fora de mktzap.somente_numeros; o MarketZap está em teste só para os números da lista")
    cz = canal_mz or canal.CanalMktZap({"contato": numero, "nome": nome})
    h = cz.localizar_atendimento(numero)
    lead = {"celular": numero, "nome": nome, "mktzap_protocolo": (h or {}).get("protocol"), "mktzap_history_id": (h or {}).get("id")}
    agora = datetime.now(timezone.utc)
    estado = passagem.ler_estado(cz.mz, lead)
    minutos = float(passagem.cfg().get("protecao_ao_vivo_minutos", 30))
    plano = {"numero": numero, "executar": executar,
             "atendimento": {k: (h or {}).get(k) for k in ("id", "protocol", "sector_id", "operator_assigned_id", "closed_at")} if h else None,
             "mensagens": len(estado.mensagens), "por_quem": {q: sum(1 for x in estado.mensagens if x["quem"] == q) for q in ("lead", "atendente", "automatica")},
             "ultima_do_lead_em": estado.ultima_do_lead_em, "janela_24h_aberta": estado.janela_aberta(agora), "ao_vivo": estado.aberto and estado.ao_vivo(agora, minutos)}
    if not executar:
        plano["faria"] = ("esperar: conversa ao vivo (alguém escreveu há menos de %d min)" % minutos if plano["ao_vivo"]
                          else "continuar pelo contexto, sem template e sem apresentação (se a triagem recomendar assumir)"
                          if estado.aberto and plano["janela_24h_aberta"] and passagem.cfg().get("continuar_pelo_contexto", True)
                          else "template de primeiro contato (se a triagem recomendar assumir)")
        return plano
    if cliente is None:
        import anthropic
        cliente = anthropic.Anthropic(api_key=config.segredo("ANTHROPIC_API_KEY"), max_retries=1, timeout=60.0)
    av = passagem.avaliar(lead, agora, mz=cz.mz, ts=None, agendados=None, cliente=cliente)
    plano.update({"acao": av.acao, "motivo": av.motivo, "triagem": av.triagem})
    if av.acao == "contexto":
        plano["conversa_id"] = passagem.assumir_por_contexto(db, cz, numero, lead, av, agora, teste=True)
        (continuar or disparos._ApoioPassagem(passagem.cfg()).continuar)(plano["conversa_id"])
    elif av.acao == "template":
        r = enviar(numero, "T1", nome, dry_run=False, db=db, canal_mz=cz)
        passagem.anexar_ao_template(db, r["conversa_id"], av)
        plano.update({"conversa_id": r["conversa_id"], "template": r["template"]})
    return plano


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser()
    ap.add_argument("numero")
    ap.add_argument("--passagem", action="store_true", help="ensaio da passagem recepção → Celeste (sem --enviar, só mostra o que faria)")
    ap.add_argument("--codigo", default="T1")
    ap.add_argument("--nome")
    ap.add_argument("--template", help="nome de outro template do número oficial (no lugar do template da Celeste)")
    ap.add_argument("--parametro", action="append", dest="parametros", help="parâmetro {{n}} do --template, na ordem (repetir)")
    ap.add_argument("--nao-mover-setor", action="store_true", help="não mover nem tirar a atendente (só para diagnóstico)")
    ap.add_argument("--enviar", action="store_true")
    a = ap.parse_args()
    if a.passagem:
        print(json.dumps(passagem_teste(a.numero, a.nome, executar=a.enviar), ensure_ascii=False, indent=2, default=str))
        raise SystemExit(0)
    print(json.dumps(enviar(a.numero, a.codigo, a.nome, dry_run=not a.enviar, template=a.template,
                            parametros=a.parametros if a.template else None, mover_setor=not a.nao_mover_setor),
                     ensure_ascii=False, indent=2, default=str))
