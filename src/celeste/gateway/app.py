# -*- coding: utf-8 -*-
"""Gateway — a porta de entrada: recebe o webhook da Meta, valida, grava e enfileira com debounce.

Não pensa: só prepara. A resposta é responsabilidade do Orquestrador.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request, Response
from google.cloud import firestore, tasks_v2
from google.protobuf import timestamp_pb2

from celeste.comum import config, entrada, indicacoes, lead_novo, telefones
from celeste.ferramentas import canal, meta

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("gateway")
app = FastAPI(title="Celeste · Gateway")

db = firestore.Client(project=config.PROJETO_GCP)
FILA = os.environ.get("FILA_TASKS", "celeste-debounce")
URL_ORQUESTRADOR = os.environ.get("URL_ORQUESTRADOR", "")
SA_TASKS = os.environ.get("SA_TASKS", f"celeste-gateway@{config.PROJETO_GCP}.iam.gserviceaccount.com")


@app.get("/status")  # /healthz é interceptado pelo front-end do Google no Cloud Run
def healthz():
    return {"ok": True, "servico": "gateway"}


@app.get("/webhook")
def verificar(request: Request):
    """Verificação do webhook pela Meta (hub.challenge)."""
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == config.segredo("META_VERIFY_TOKEN"):
        return Response(content=q.get("hub.challenge", ""), media_type="text/plain")
    raise HTTPException(403, "verify token inválido")


@app.post("/webhook")
async def receber(request: Request):
    corpo = await request.body()
    if not meta.assinatura_valida(corpo, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(403, "assinatura inválida")
    payload = json.loads(corpo)
    for ev in meta.normalizar_webhook(payload):
        try:
            _processar(ev)
        except Exception:  # nunca devolver erro à Meta por um evento; ela reenviaria tudo
            log.exception("falha ao processar evento %s", ev.get("wamid"))
    return {"ok": True}


def _processar(ev: dict) -> None:
    # 25/11/2026: o app da Celeste também recebe o webhook do número oficial (MarketZap). De lá, só entra mensagem de lead com
    # conversa da Celeste nesse canal (aberta por template dela); todo o resto (recepção, pacientes, status) é descartado sem gravar.
    origem = canal.canal_do_numero(ev.get("phone_number_id"))
    if origem is None:
        log.warning("evento de número desconhecido (%s) descartado", ev.get("phone_number_id"))
        return
    if ev["kind"] == "status":
        if origem == "meta":
            _gravar_status(ev)
        return
    if _antiga(ev["timestamp"]):
        log.info("mensagem %s descartada: anterior ao corte", ev.get("wamid"))
        return
    telefone = ev["de"]
    if origem == "mktzap":
        conv_ref = _conversa_mktzap(telefone, ev.get("nome"))
        if conv_ref is None:
            _talvez_lead_novo(ev)   # 14/12/2026: lead que acabou de chegar, com final da Celeste, vai para a triagem do orquestrador
            return   # não é conversa da Celeste: o MarketZap cuida; nada é gravado na conversa
    else:
        conv_ref = _conversa_aberta(telefone, ev.get("nome"))
    if not entrada.gravar_mensagem(conv_ref, ev):   # idempotência: a Meta reenvia webhooks
        return
    _agendar_debounce(conv_ref.id, ev["tipo"])


def _talvez_lead_novo(ev: dict) -> None:
    """14/12/2026 (clínica): mensagem no número oficial de alguém que a Celeste não conhece. Se o número pode ser lead novo dela
    (configuração ligada, final do celular, fora das listas da equipe), a mensagem fica guardada em `leads_novos_triagem` e o
    orquestrador decide (MarketZap + TI Saúde). O gateway não mexe no atendimento nem cria conversa."""
    telefone = ev["de"]
    if not lead_novo.ativo() or ev.get("tipo") == "reaction" or canal.nunca_atender(telefone):
        return
    cfg = db.collection("config").document("atendimento").get().to_dict() or {}
    if not lead_novo.candidato(telefone, {str(x) for x in (cfg.get("numeros_teste") or [])}):
        return
    numeros = telefones.variantes(telefone)
    if not lead_novo.e_ensaio(telefone):
        for n in numeros:   # quem a Celeste já conhece (lead da base, conversa anterior, campanha da clínica) não é lead novo
            if db.collection("leads").document(n).get().exists or db.collection("campanha_contatos").document(n).get().exists:
                return
            if next(iter(db.collection("conversas").where("contato", "==", n).limit(1).stream()), None) is not None:
                return
    ref = db.collection(lead_novo.COLECAO).document(telefone)
    tri = ref.get().to_dict() or {}
    agora = datetime.now(timezone.utc)
    if tri.get("decisao") == "recusado" and isinstance(tri.get("ate"), datetime) and tri["ate"] > agora and not lead_novo.e_ensaio(telefone):
        return   # já conferido há pouco: não é lead novo (paciente, contato antigo, equipe já respondeu…)
    if any((e or {}).get("wamid") == ev["wamid"] for e in (tri.get("eventos") or [])):
        return   # webhook reenviado
    novo = tri.get("decisao") != "pendente"
    ref.set({"telefone": telefone, "nome": ev.get("nome") or tri.get("nome"), "decisao": "pendente", "atualizado_em": agora,
             "eventos": ([] if novo else (tri.get("eventos") or [])) + [lead_novo.evento_para_guardar(ev)],
             **({"criado_em": agora, "motivo": None, "ate": None, "conversa_id": None} if novo else {})}, merge=True)
    _agendar_tarefa("/novo-lead", {"telefone": telefone}, float(lead_novo.cfg().get("espera_segundos", 8)))


def _antiga(timestamp: int) -> bool:
    """Mensagens represadas pela Meta com data anterior ao corte configurado não entram no painel."""
    corte = config.parametros()["ia"].get("ignorar_mensagens_antes_de")
    if not corte:
        return False
    limite = datetime.combine(date.fromisoformat(str(corte)), datetime.min.time(), tzinfo=ZoneInfo(config.FUSO))
    return datetime.fromtimestamp(int(timestamp), tz=timezone.utc) < limite


def _conversa_aberta(telefone: str, nome: str | None):
    """Conversa aberta do número, pelas duas grafias brasileiras (com e sem o 9º dígito; 03/11/2026, casos Adryano e Steffany).
    `contato` é o número da base da clínica (chave de leads/ e contatos/); `wa_id` é o que a Meta usa quando difere."""
    numeros = telefones.variantes(telefone)
    achada = _aberta_do_canal(numeros, telefone, "meta")
    if achada is not None:
        return achada
    recente = _conversa_fechada_recente(numeros)
    if recente is not None:
        # 03/11/2026 (caso Rute): "Obrigada" logo depois do encerramento abria uma conversa nova, sem histórico, e a Celeste se
        # apresentava de novo. Conversa fechada há menos de `reabrir_conversa_fechada_horas` é reaberta, com o histórico
        campos = {"aberta": True, "reaberta_em": firestore.SERVER_TIMESTAMP}
        if (recente.to_dict() or {}).get("contato") != telefone:
            campos["wa_id"] = telefone
        recente.reference.set(campos, merge=True)
        return recente.reference
    # frente: lead da base que JÁ recebeu template da Celeste (passo > 0) é Leads Perdidos; quem não está, ou ainda não foi
    # disparado, fica SEM frente (25/10/2026, decisão da clínica: a IA só atende quem ela mesma abordou)
    frente, campanha, teste = None, None, False
    cfg = db.collection("config").document("atendimento").get().to_dict() or {}
    contato_base, lead = telefone, None
    for n in numeros:
        doc = db.collection("leads").document(n).get()
        if doc.exists:
            contato_base, lead = n, doc
            break
    testes = {str(x) for x in (cfg.get("numeros_teste") or [])}
    if set(numeros) & testes:
        frente, teste = "leads_perdidos", True            # número de teste da clínica: Celeste atende como lead novo, TI Saúde simulado
        contato_base = next(n for n in numeros if n in testes)
    elif lead is not None and int((lead.to_dict() or {}).get("passo") or 0) > 0:
        frente = "leads_perdidos"
    elif indicacoes.ativa(db, numeros) is not None:
        return _conversa_da_indicacao(numeros, telefone, nome, None)   # 08/12/2026: contato indicado por um lead da Celeste
    else:
        for n in numeros:
            cc = db.collection("campanha_contatos").document(n).get()
            if cc.exists:  # recebeu disparo dos fluxos da clínica (Inativos/Retorno/Geral): a IA não atende
                frente, campanha = "campanha", cc.to_dict().get("campanha")
                nome = nome or cc.to_dict().get("nome")
                contato_base = n
                break
    contato = db.collection("contatos").document(contato_base)
    if not contato.get().exists:
        contato.set({"telefone": contato_base, "nome": nome, "criado_em": firestore.SERVER_TIMESTAMP, "opt_out": False,
                     "origem": frente or "espontaneo"}, merge=True)
    ref = db.collection("conversas").document()
    ref.set({"contato": contato_base, "wa_id": telefone if telefone != contato_base else None, "nome": nome, "frente": frente,
             "campanha": campanha, "modo": "ia", "status": "Em conversa", "aberta": True, "criado_em": firestore.SERVER_TIMESTAMP,
             "origem": "espontaneo", "teste": teste})
    return ref


def _canal(d: dict) -> str:
    return d.get("canal") or "meta"


def _aberta_do_canal(numeros: list[str], telefone: str, nome_canal: str):
    """Conversa aberta destes números NESTE canal (o mesmo lead pode ter uma no número atual e outra no oficial)."""
    for n in numeros:
        for c in db.collection("conversas").where("contato", "==", n).where("aberta", "==", True).stream():
            d = c.to_dict() or {}
            if _canal(d) != nome_canal:
                continue
            if n != telefone and d.get("wa_id") != telefone:
                c.reference.set({"wa_id": telefone}, merge=True)   # a resposta da Celeste vai para o número que a Meta usa
            return c.reference
    return None


def _conversa_mktzap(telefone: str, nome: str | None = None):
    """Conversa da Celeste no número oficial: aberta, ou fechada há pouco (reaberta como no número atual). Não cria conversa de
    lead: no MarketZap a Celeste só atende quem ela mesma abordou por template (decisão de 25/11/2026). Exceção (03/12/2026):
    número de TESTE que escreve "do nada" ganha uma conversa nova de teste, como no número atual."""
    numeros = telefones.variantes(telefone)
    if canal.nunca_atender(telefone):
        return None   # 09/12/2026 (clínica): número da equipe; a Celeste nunca atende nem puxa (mktzap.nunca_atender)
    # 04/12/2026: enquanto o MarketZap está em teste, a Celeste só atende no número oficial os números de mktzap.somente_numeros
    so = {str(x) for x in (config.parametros().get("mktzap", {}).get("somente_numeros") or [])}
    if so and not any(n in so for n in numeros):
        return None   # fora do teste: o atendimento é da equipe, no MarketZap
    achada = _aberta_do_canal(numeros, telefone, "mktzap")
    if lead_novo.ativo() and lead_novo.e_ensaio(telefone):
        # 14/12/2026: o número de ensaio entra SEMPRE como lead que acabou de chegar, ignorando o histórico dele no número oficial.
        # Só continua numa conversa aberta se ela for a de lead novo do ensaio em curso ("Encerrar e reiniciar" no painel recomeça).
        return achada if achada is not None and (achada.get().to_dict() or {}).get("lead_novo") else None
    if achada is not None:
        return achada
    recente = _conversa_fechada_recente(numeros, "mktzap")
    if recente is not None and (recente.to_dict() or {}).get("status") == "Encaminhado à recepção":
        return None   # lead já passado para a equipe: a conversa segue com as pessoas no MarketZap
    if recente is None and config.parametros().get("mktzap", {}).get("reabrir_conversa_do_lead"):
        recente = _conversa_do_lead_da_celeste(numeros)   # 07/12/2026: lead da Celeste fica com a Celeste, mesmo depois de dias
    if recente is None and indicacoes.ativa(db, numeros) is not None:
        return _conversa_da_indicacao(numeros, telefone, nome, "mktzap")   # 08/12/2026: contato indicado por um lead da Celeste
    if recente is None:
        cfg = db.collection("config").document("atendimento").get().to_dict() or {}
        testes = {str(x) for x in (cfg.get("numeros_teste") or [])}
        if so:
            testes &= so   # 04/12/2026: número de teste da equipe que não está na lista do MarketZap não ganha conversa
        # 09/12/2026 (incidente Tati): com somente_numeros vazio, toda a lista numeros_teste (com gente da equipe) voltava a valer
        testes &= {str(x) for x in (config.parametros().get("mktzap", {}).get("teste_espontaneo") or [])}
        base = next((n for n in numeros if n in testes), None)
        if base is not None and lead_novo.ativo() and lead_novo.e_ensaio(telefone):
            return None   # 14/12/2026: número de ensaio do lead novo entra pelo mesmo caminho de um lead que acabou de chegar
        if base is None:
            return None   # não é conversa da Celeste nem número de teste: o MarketZap cuida
        ref = db.collection("conversas").document()
        ref.set({"contato": base, "wa_id": telefone if telefone != base else None, "nome": nome, "frente": "leads_perdidos",
                 "campanha": None, "modo": "ia", "status": "Em conversa", "aberta": True, "criado_em": firestore.SERVER_TIMESTAMP,
                 "origem": "espontaneo", "teste": True, "canal": "mktzap"})
        return ref
    campos = {"aberta": True, "reaberta_em": firestore.SERVER_TIMESTAMP}
    if (recente.to_dict() or {}).get("contato") != telefone:
        campos["wa_id"] = telefone
    recente.reference.set(campos, merge=True)
    return recente.reference


def _conversa_da_indicacao(numeros: list[str], telefone: str, nome: str | None, nome_canal: str | None):
    """08/12/2026 (clínica): a pessoa que um lead indicou ("vou passar o seu contato para a minha filha") escreveu. Abre a conversa
    dela na frente da Celeste, com o resumo do caso que o lead contou; no número oficial o orquestrador traz o atendimento para o
    setor da Celeste (mktzap.trazer_de_volta). A indicação vale uma vez."""
    numero, ind = indicacoes.ativa(db, numeros)
    base = numero if numero in numeros else telefone
    contato = db.collection("contatos").document(base)
    if not contato.get().exists:
        contato.set({"telefone": base, "nome": nome or ind.get("nome"), "criado_em": firestore.SERVER_TIMESTAMP, "opt_out": False,
                     "origem": "indicacao"}, merge=True)
    ref = db.collection("conversas").document()
    campos = {"contato": base, "wa_id": telefone if telefone != base else None, "nome": nome or ind.get("nome"), "frente": "leads_perdidos",
              "campanha": None, "modo": "ia", "status": "Em conversa", "aberta": True, "criado_em": firestore.SERVER_TIMESTAMP,
              "teste": False, **indicacoes.campos_conversa(ind)}
    if nome_canal:
        campos["canal"] = nome_canal
    ref.set(campos)
    indicacoes.marcar_usada(db, numero, ref.id)
    log.info("conversa %s aberta por indicação (indicado por %s)", ref.id, (ind.get("indicado_por") or {}).get("conversa_id"))
    return ref


def _conversa_do_lead_da_celeste(numeros: list[str]):
    """07/12/2026 (clínica): lead que continua na base da Celeste no número oficial (elegível, sem opt-out, esteira no MarketZap) e
    volta a escrever depois de a conversa dela ter fechado: devolve a última conversa dele nesse canal, para ser reaberta com o
    histórico. Não vale para quem a Celeste passou à equipe nem para conversa reiniciada pelo painel."""
    for n in numeros:
        lead = db.collection("leads").document(n).get().to_dict() or {}
        da_base = bool(lead.get("elegivel")) and not lead.get("opt_out") and lead.get("canal_esteira") == "mktzap" and int(lead.get("passo") or 0) > 0
        if not da_base and not lead_novo.ativo():
            continue
        melhor, melhor_em = None, None
        for c in db.collection("conversas").where("contato", "==", n).stream():
            d = c.to_dict() or {}
            if _canal(d) != "mktzap" or d.get("aberta"):
                continue
            if not da_base and not (d.get("lead_novo") and not d.get("opt_out")):   # 14/12/2026: lead novo ainda fora da base também fica com a Celeste
                continue
            em = max((v for v in (d.get("ultima_msg_celeste_em"), d.get("ultima_msg_lead_em"), d.get("ultimo_template_em"), d.get("criado_em"))
                      if isinstance(v, datetime)), default=None)
            if em is not None and (melhor_em is None or em > melhor_em):
                melhor, melhor_em = c, em
        if melhor is not None:
            status = (melhor.to_dict() or {}).get("status")
            return None if status in ("Encaminhado à recepção", "Encerrada (reiniciada)") else melhor
    return None


def _conversa_fechada_recente(numeros: list[str], nome_canal: str = "meta"):
    """A conversa fechada mais recente destes números, se o último movimento foi há menos de N horas (config ia.reabrir_conversa_fechada_horas).
    Conversa encerrada pelo botão do painel (status 'Encerrada (reiniciada)') nunca é reaberta: a próxima mensagem abre uma nova."""
    horas = float(config.parametros()["ia"].get("reabrir_conversa_fechada_horas") or 0)
    if horas <= 0:
        return None
    limite = datetime.now(timezone.utc) - timedelta(hours=horas)
    melhor, melhor_em = None, None
    for n in numeros:
        for c in db.collection("conversas").where("contato", "==", n).stream():
            d = c.to_dict() or {}
            if _canal(d) != nome_canal:
                continue
            if d.get("aberta") or d.get("status") == "Encerrada (reiniciada)":   # 04/11/2026: 'Encerrar e reiniciar' no painel = conversa nova de verdade, mesmo dentro das 24 h
                continue
            em = max((v for v in (d.get("ultima_msg_celeste_em"), d.get("ultima_msg_lead_em"), d.get("opt_out_em"), d.get("criado_em"))
                      if isinstance(v, datetime)), default=None)
            if em is not None and em >= limite and (melhor_em is None or em > melhor_em):
                melhor, melhor_em = c, em
    return melhor


def _gravar_status(ev: dict) -> None:
    db.collection("status_entrega").document(ev["wamid"]).set({
        "para": ev.get("para"), "status": ev.get("status"), "erros": ev.get("erros"), "categoria": ev.get("categoria"),
        "cobravel": ev.get("cobravel"), "em": datetime.fromtimestamp(ev["timestamp"], tz=timezone.utc)}, merge=True)


def _agendar_debounce(conversa_id: str, tipo: str) -> None:
    """Enfileira 'responder conversa X' com atraso; o orquestrador ignora tarefas obsoletas."""
    if not URL_ORQUESTRADOR:
        log.warning("URL_ORQUESTRADOR não definida; debounce não agendado")
        return
    cfg = config.parametros()["ia"]["agrupamento_mensagens"]
    espera = cfg["espera_apos_audio_segundos"] if tipo in ("audio", "voice") else cfg["espera_padrao_segundos"]
    versao = datetime.now(timezone.utc).isoformat()
    db.collection("conversas").document(conversa_id).set({"debounce_versao": versao}, merge=True)
    _agendar_tarefa("/responder", {"conversa_id": conversa_id, "versao": versao}, espera)


def _agendar_tarefa(caminho: str, corpo: dict, espera: float) -> None:
    if not URL_ORQUESTRADOR:
        log.warning("URL_ORQUESTRADOR não definida; tarefa %s não agendada", caminho)
        return
    cliente = tasks_v2.CloudTasksClient()
    fila = cliente.queue_path(config.PROJETO_GCP, config.REGIAO, FILA)
    quando = timestamp_pb2.Timestamp(); quando.FromDatetime(datetime.now(timezone.utc) + timedelta(seconds=espera))
    cliente.create_task(parent=fila, task=tasks_v2.Task(
        schedule_time=quando,
        http_request=tasks_v2.HttpRequest(
            http_method=tasks_v2.HttpMethod.POST, url=f"{URL_ORQUESTRADOR}{caminho}",
            headers={"Content-Type": "application/json"},
            body=json.dumps(corpo).encode(),
            oidc_token=tasks_v2.OidcToken(service_account_email=SA_TASKS))))
