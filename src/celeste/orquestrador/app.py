# -*- coding: utf-8 -*-
"""Orquestrador — a Celeste em si.

Recebe do Cloud Tasks "responda a conversa X (versão V)", e:
  1. descarta tarefas obsoletas (chegou mensagem nova depois → outra tarefa virá);
  2. monta o histórico (texto, transcrição de áudio, imagens) a partir do Firestore;
  3. chama o Claude com as ferramentas (TI Saúde, vídeos, encaminhar, opt-out);
  4. respeita o ritmo humano e envia os balões pela Meta;
  5. registra tudo (mensagens, chamadas, custo) para o painel e o espelho no BigQuery.
"""
from __future__ import annotations

import base64
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from google.cloud import firestore, storage
from pydantic import BaseModel

from celeste.comum import config, entrada, indicacoes, lead_novo, nomes
from celeste.ferramentas import canal, meta, tisaude, transcricao
from celeste.ferramentas.tisaude_simulado import TiSaudeSimulado
from celeste.orquestrador import abertura, ferramentas_ia, lembretes_texto, motor, referencias, silencio

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orquestrador")
STATUS_JA_AGENDADA = "Consulta já agendada"   # 10/12/2026: lead disse que a consulta já está marcada (dele ou do familiar)
app = FastAPI(title="Celeste · Orquestrador")

db = firestore.Client(project=config.PROJETO_GCP)
BUCKET = os.environ.get("BUCKET_MIDIA", f"celeste-midia-{config.PROJETO_GCP}")
SIMULAR_DELAY = os.environ.get("SIMULAR_DELAY", "1") == "1"   # desligar em testes locais
# 10/12/2026: logo depois do clique no botão do template, o MarketZap às vezes ainda não registrou a resposta do lead e recusa
# a mídia com "finalização da janela de conversa livre da Meta" (o texto, segundos depois, passa). Nova tentativa após estas esperas (s).
ESPERAS_JANELA_MKTZAP = (5, 10, 20)
MAX_ARQUIVOS_SEGUIDOS = 2   # clínica, 06/11/2026: no máximo 2 vídeos/imagens numa mesma resposta
MAX_ARQUIVOS_REFERENCIAS = 4   # 17/12/2026 (clínica): pediu fotos/referências = até 3 antes e depois + vídeo da Dra. Antonella Tosti
FUSO = ZoneInfo(config.FUSO)
FRENTES_IA = {f for f, cfg in config.parametros()["frentes"].items() if cfg.get("ativa")}   # hoje: leads_perdidos

_motor: motor.Motor | None = None
_meta: meta.Meta | None = None
_ts: tisaude.TiSaude | None = None


def _svc():
    global _motor, _meta, _ts
    _motor = _motor or motor.Motor()
    _meta = _meta or meta.Meta()
    _ts = _ts or tisaude.TiSaude()
    return _motor, _meta, _ts


class Pedido(BaseModel):
    conversa_id: str
    versao: str
    continuar: bool = False   # 07/12/2026: conversa assumida da recepção (jobs/passagem.py): a Celeste fala sem mensagem nova do lead


# Turno interno quando a Celeste assume uma conversa em que a ÚLTIMA mensagem foi da equipe (não há mensagem nova do lead)
CONTINUAR_INSTRUCAO = (
    "[instrução interna do sistema, NÃO é mensagem do lead] Você acabou de assumir este atendimento, que estava com a recepção. "
    "A última mensagem da conversa foi da equipe e o lead ainda não respondeu. Escreva agora a próxima mensagem, retomando do ponto "
    "em que a conversa parou (veja o resumo e a pendência no contexto), no mesmo assunto, sem se apresentar, sem cumprimentar de novo "
    "e sem repetir o que a equipe já informou. Uma mensagem curta, natural, que ajude o lead a dar o próximo passo.")


@app.get("/status")  # /healthz é interceptado pelo front-end do Google no Cloud Run
def healthz():
    return {"ok": True, "servico": "orquestrador"}


class PedidoLeadNovo(BaseModel):
    telefone: str


@app.post("/novo-lead")
def novo_lead(p: PedidoLeadNovo):
    """14/12/2026 (clínica): alguém que a Celeste não conhece escreveu ao número oficial e o gateway guardou a mensagem. Aqui se
    confere se é LEAD NOVO (primeiro atendimento do contato, aberto no setor da recepção, sem resposta de ninguém da equipe, celular
    que não é de paciente). Se for: nasce a conversa da Celeste com as mensagens guardadas e ela responde (a resposta traz o
    atendimento para o setor dela). Se não for: fica a recusa gravada e nada é tocado no MarketZap."""
    if not lead_novo.ativo():
        return {"ok": True, "ignorado": "lead novo desligado (mktzap.novos_leads.ativo)"}
    tref = db.collection(lead_novo.COLECAO).document(p.telefone)
    tri = _reservar_triagem(tref)
    if tri is None:
        return {"ok": True, "ignorado": "triagem já decidida, inexistente ou em conferência por outra tarefa"}
    try:
        return _decidir_lead_novo(p, tref, tri)
    except Exception:   # falhou no meio (MarketZap/TI Saúde fora do ar): solta a reserva para a fila tentar de novo
        tref.set({"conferindo_desde": None}, merge=True)
        raise


def _reservar_triagem(tref) -> dict | None:
    """14/12/2026 (caso do final 3231): duas mensagens seguidas do lead agendam duas tarefas /novo-lead; as duas liam "pendente" e
    cada uma criava uma conversa (apresentação e lembrete em dobro). A reserva é uma transação: só uma tarefa confere por vez.
    Reserva com mais de 3 minutos é de tarefa que morreu e pode ser retomada."""
    @firestore.transactional
    def _tx(tx):
        tri = tref.get(transaction=tx).to_dict() or {}
        agora = datetime.now(timezone.utc)
        if not lead_novo.pode_conferir(tri, agora):
            return None
        tx.set(tref, {"conferindo_desde": agora}, merge=True)
        return tri
    return _tx(db.transaction())


def _decidir_lead_novo(p: PedidoLeadNovo, tref, tri: dict) -> dict:
    agora = datetime.now(timezone.utc)
    ensaio = lead_novo.e_ensaio(p.telefone)
    if canal.nunca_atender(p.telefone):
        aceito, motivo, mz_canal = False, "número da equipe (mktzap.nunca_atender)", None
    else:
        from celeste.jobs import passagem
        mz_canal = canal.CanalMktZap({"contato": p.telefone, "nome": tri.get("nome")})
        try:
            h = mz_canal.localizar_atendimento(p.telefone, tentativas=3)
            mensagens = passagem.normalizar(mz_canal.mz.mensagens(h["id"])) if h else []
            outros = [a for a in mz_canal.mz.atendimentos(contact_id=h.get("contact_id"), criados_desde=agora - timedelta(days=730))
                      if a.get("id") != h.get("id")] if h and h.get("contact_id") and not ensaio else []
            pacientes = [] if ensaio else _svc()[2].listar_por_celular(p.telefone)
        except Exception as e:   # noqa: BLE001  (MarketZap ou TI Saúde fora do ar: a fila tenta de novo; sem decisão, o lead segue com a equipe)
            log.warning("lead novo %s: conferência falhou (%s)", p.telefone[-4:], str(e)[:200])
            raise HTTPException(503, "conferência do lead novo indisponível")
        aceito, motivo = lead_novo.avaliar(h, mensagens, outros, pacientes, agora, ensaio=ensaio)
    if not aceito:
        tref.set({"decisao": "recusado", "motivo": motivo, "decidido_em": agora, "conferindo_desde": None,
                  "ate": agora + timedelta(hours=float(lead_novo.cfg().get("recusa_horas", 12))), "eventos": []}, merge=True)
        log.info("lead novo %s recusado: %s", p.telefone[-4:], motivo)
        return {"ok": True, "lead_novo": False, "motivo": motivo}
    h = mz_canal.atendimento or {}
    contato = db.collection("contatos").document(p.telefone)
    if not contato.get().exists:
        contato.set({"telefone": p.telefone, "nome": tri.get("nome"), "criado_em": agora, "opt_out": False, "origem": "lead_novo"}, merge=True)
    ref = db.collection("conversas").document()
    ref.set({"contato": p.telefone, "wa_id": None, "nome": tri.get("nome"), "frente": "leads_perdidos", "campanha": None, "modo": "ia",
             "status": "Em conversa", "aberta": True, "criado_em": agora, "origem": "lead_novo", "lead_novo": True, "lead_novo_em": agora,
             "teste": bool(ensaio), "canal": "mktzap", "mktzap_setor_entrada": h.get("sector_id"), **mz_canal.campos_conversa()})
    for ev in sorted(tri.get("eventos") or [], key=lambda e: int(e.get("timestamp") or 0)):
        entrada.gravar_mensagem(ref, ev)
    for ev in sorted((tref.get().to_dict() or {}).get("eventos") or [], key=lambda e: int(e.get("timestamp") or 0)):
        entrada.gravar_mensagem(ref, ev)   # mensagem que chegou durante a conferência (a gravação ignora as repetidas)
    versao = agora.isoformat()
    ref.set({"debounce_versao": versao}, merge=True)
    tref.set({"decisao": "aceito", "motivo": None, "decidido_em": agora, "conversa_id": ref.id, "eventos": [], "conferindo_desde": None}, merge=True)
    log.info("lead novo %s aceito: conversa %s (atendimento %s, setor %s)", p.telefone[-4:], ref.id, h.get("protocol"), h.get("sector_id"))
    return {"ok": True, "lead_novo": True, "conversa_id": ref.id, "resposta": responder(Pedido(conversa_id=ref.id, versao=versao))}


# ---------------------------------------------------------------------------------------------------------------- alerta de falha
_JANELA_FECHADA = ("janela de conversa livre", "re-engagement", "131047")   # janela de 24 h fechada: esperado, não é falha da Celeste


def motivo_da_falha(e: Exception) -> str:
    t = str(e)
    if "credit balance is too low" in t:
        return "sem crédito na API da Anthropic. Recarregar em console.anthropic.com/settings/billing"
    if "overloaded" in t.lower() or "529" in t:
        return "API da Anthropic sobrecarregada (instabilidade passageira)"
    return f"{type(e).__name__}: {t[:160]}"


def _alertar_falha(conversa_id: str, e: Exception) -> None:
    """17/12/2026 (Tecnologia): das 10h00 às 10h05 a Celeste ficou sem crédito na Anthropic e ninguém soube (caso Janaina). Toda falha
    ao responder um lead manda um aviso ao celular de `relatorio_agendamentos.destinatarios` (número antigo, texto livre), no máximo
    1 por tipo de falha a cada `alerta_falha.intervalo_minutos`. Janela de 24 h fechada não é falha."""
    try:
        if any(x in str(e) for x in _JANELA_FECHADA):
            return
        cfg = config.parametros().get("alerta_falha") or {}
        if not cfg.get("ativo", True):
            return
        motivo = motivo_da_falha(e)
        chave = motivo[:40].replace("/", "_").replace(".", "_")
        aref = db.collection("config").document("alertas_falha")
        ult = ((aref.get().to_dict() or {}).get("ultimos") or {}).get(chave)
        agora = datetime.now(timezone.utc)
        if ult and (agora - ult).total_seconds() < 60 * float(cfg.get("intervalo_minutos", 30)):
            return
        aref.set({"ultimos": {chave: agora}}, merge=True)
        contato = str((db.collection("conversas").document(conversa_id).get().to_dict() or {}).get("contato") or "")
        texto = (f"⚠️ A Celeste não conseguiu responder um lead (final {contato[-4:] or '?'}) às "
                 f"{agora.astimezone(ZoneInfo('America/Sao_Paulo')).strftime('%Hh%M')}.\nMotivo: {motivo}")
        mt = meta.Meta()
        for numero in (config.parametros().get("relatorio_agendamentos") or {}).get("destinatarios") or []:
            try:
                mt.enviar_texto(str(numero), texto)
            except Exception as e2:   # noqa: BLE001 — janela do número antigo fechada
                log.warning("alerta de falha não entregue ao final %s: %s", str(numero)[-4:], str(e2)[:200])
    except Exception as e3:   # noqa: BLE001 — o alerta nunca derruba nada
        log.warning("alerta de falha não montado: %s", e3)


@app.post("/responder")
def responder(p: Pedido):
    try:
        return _responder(p)
    except HTTPException:
        raise
    except Exception as e:
        _alertar_falha(p.conversa_id, e)
        raise


def _responder(p: Pedido):
    ref = db.collection("conversas").document(p.conversa_id)
    conv = ref.get().to_dict()
    if not conv:
        raise HTTPException(404, "conversa não existe")
    if p.continuar and conv.get("assumida_da_recepcao") and not conv.get("debounce_versao"):
        # conversa recém-assumida: ainda não passou pelo gateway, então não tem versão. Se o lead escrever antes desta resposta
        # sair, o gateway troca a versão e esta tarefa fica obsoleta (a mensagem dele dispara a resposta normal)
        ref.set({"debounce_versao": p.versao}, merge=True)
        conv["debounce_versao"] = p.versao
    if conv.get("debounce_versao") != p.versao:
        return {"ok": True, "ignorado": "tarefa obsoleta"}
    if not conv.get("aberta", True) or conv.get("modo", "ia") != "ia":
        return {"ok": True, "ignorado": "conversa fechada/pausada"}
    if conv.get("frente") not in FRENTES_IA and not _e_numero_teste(conv.get("contato", "")):
        return _orientar_recepcao(ref, conv)   # sem frente ou campanha da recepção: a IA não atende
    if not _pode_responder(conv.get("contato", "")) and not _liberada(conv):   # 08/12/2026: indicado por um lead; 09/12: liberada pela equipe
        if _cfg_atendimento().get("modo", "teste") == "producao":   # 25/10/2026: lead da base ainda não disparado → mesmo caminho de quem não tem frente
            return _orientar_recepcao(ref, conv)
        ref.set({"pendente_resposta": False, "modo_teste_ignorado": True}, merge=True)
        log.info("modo teste: número fora da lista; mensagem gravada sem resposta (conversa %s)", p.conversa_id)
        return {"ok": True, "ignorado": "modo teste: número não autorizado"}
    if _custo_hoje() >= float(config.parametros()["modelos"]["cap_diario_usd"]):
        ref.set({"pausada_por_custo": True}, merge=True)
        log.error("cap diário de custo atingido; conversa %s pausada", p.conversa_id)
        return {"ok": False, "ignorado": "cap diário de custo"}
    conv["id"] = p.conversa_id
    inicio = time.time()
    mot, mt, ts = _svc()
    mt = canal.para_conversa(conv, mt)   # 25/11/2026: conversa do número oficial responde pelo MarketZap
    bloqueio = _bloqueio_mktzap(ref, conv, mt)
    if bloqueio:
        return bloqueio

    _esperar_envio_em_andamento(ref, conv)
    lido_em = datetime.now(timezone.utc)   # tudo o que o lead mandar depois deste instante o modelo não viu nesta resposta
    historico, ultimo_wamid = _historico(ref, mt)
    if historico and historico[-1]["role"] != "user" and _reposicionar_nao_lidas(ref):
        # 13/11/2026 (caso Mí): a mensagem chegou enquanto a resposta anterior era enviada e ficou ANTES dela na ordem
        historico, ultimo_wamid = _historico(ref, mt)
    # 07/12/2026: a Celeste assumiu a conversa da recepção (janela de 24 h aberta) e ainda não falou nela: continua de onde parou
    continuar = bool(p.continuar and conv.get("assumida_da_recepcao") and not conv.get("ultima_msg_celeste_em"))
    if continuar and historico and historico[-1]["role"] != "user":
        historico.append({"role": "user", "content": CONTINUAR_INSTRUCAO})
    if not historico or historico[-1]["role"] != "user":
        ref.set({"pendente_resposta": False}, merge=True)   # 13/11/2026: inclui a reação removida, que não entra no histórico
        return {"ok": True, "ignorado": "nada novo do lead"}
    if not _reivindicar_resposta(ref, ultimo_wamid, p.versao):
        log.info("conversa %s: a mensagem %s já está sendo respondida por outra tarefa", p.conversa_id, ultimo_wamid)
        return {"ok": True, "ignorado": "mensagem já em resposta"}
    conteudo = historico[-1]["content"]   # string (só texto) ou lista de blocos (com mídia)
    texto_lead = conteudo if isinstance(conteudo, str) else " ".join(b.get("text", "") for b in conteudo if isinstance(b, dict) and b.get("type") == "text")
    if conv.get("opt_out"):
        # 03/11/2026 (caso Rute): o gateway reabre a conversa fechada há < 24 h. Só cortesia ("Obrigada", "ok", emoji) → uma linha fixa;
        # assunto de verdade → a Celeste atende com o histórico (sem se apresentar de novo); o opt-out continua valendo para templates
        if abertura.e_cortesia_solta(texto_lead):
            return _responder_cortesia_apos_opt_out(ref, conv, mt, texto_lead)
    _cancelar_retorno_se_lead_voltou(ref, conv)
    _marcar_em_conversa_se_respondeu_template(ref, conv)
    if ultimo_wamid:
        try:
            mt.marcar_lida(ultimo_wamid)
            mt.mostrar_digitando(ultimo_wamid)
        except Exception:
            pass
    conv["id"] = p.conversa_id
    acao = None if continuar else _acao_botao_t1(ref, ultimo_wamid)   # conversa assumida: os atalhos sem modelo não valem para as mensagens da recepção
    if acao in ("agora_nao", "sair", "encerrar", "quero_video"):
        if acao == "agora_nao":
            r = _responder_agora_nao(ref, conv, mt)
        elif acao == "quero_video":
            r = _responder_quero_video(ref, conv, mt)
        else:
            r = _responder_sair(ref, conv, mt, acao)
        return _responder_o_que_chegou_durante_o_botao(ref, p, lido_em, r)

    if not continuar and _acao_botao_consulta(ref, ultimo_wamid) == "confirmar_presenca":   # 26/10/2026: botão do lembrete da consulta, sem modelo
        return _responder_confirmar_presenca(ref, conv, mt)

    # 13/11/2026 (caso Andrea): despedida depois da despedida e reação a mensagem que não era pergunta ficam sem resposta, sem modelo
    calar = None if continuar else silencio.motivo(_ultimas_mensagens(ref))
    if calar:
        ref.set({"pendente_resposta": False, "sem_resposta_em": datetime.now(timezone.utc), "sem_resposta_motivo": calar}, merge=True)
        log.info("sem resposta (conversa %s): %s | lead: %r", p.conversa_id, calar, texto_lead[:80])
        if conv.get("opt_out"):   # 08/12/2026: quem já saiu e só reagiu ou se despediu de novo: a conversa e a caixinha voltam a ficar fechadas
            ref.set({"aberta": False}, merge=True)
            _finalizar_no_mktzap(ref, conv, mt)
        elif conv.get("status") == STATUS_JA_AGENDADA:   # 10/12/2026: "ok, obrigado" depois do encerramento: fecha de novo
            ref.set({"aberta": False}, merge=True)
            _finalizar_no_mktzap(ref, conv, mt, "finalizar_ja_agendada", "consulta já agendada")
        elif conv.get("status") == "Achou caro":   # 14/12/2026: "ok, obrigado" depois de achar caro: a caixinha volta a ficar fechada
            _finalizar_no_mktzap(ref, conv, mt, "finalizar_achou_caro", "lead achou caro")
        elif conv.get("status") in _status_fora_do_perfil():   # 16/12/2026: "ok, obrigado" depois da despedida: fecha de novo
            _finalizar_no_mktzap(ref, conv, mt, "finalizar_fora_do_perfil", f"fora do perfil: {conv.get('status')}")
        elif conv.get("status") == "Não é lead":   # 16/12/2026: escreveu de novo depois de marcado: a caixinha volta a ficar fechada
            ref.set({"aberta": False}, merge=True)
            _finalizar_no_mktzap(ref, conv, mt, "finalizar_nao_e_lead", "não é lead")
        return {"ok": True, "enviado": 0, "sem_resposta": calar}

    # 21/12/2026 (clínica): resposta automática de WhatsApp Business não recebe resposta; quem nunca escreveu nada além dela é
    # "Não é lead" e a caixinha fecha no MarketZap
    if not continuar:
        automatica, ja_conversou = silencio.so_respostas_automaticas(_ultimas_mensagens(ref, 60))
        if automatica:
            return _responder_resposta_automatica(ref, conv, mt, ja_conversou, texto_lead)

    # abertura sem modelo (15/10/2026): conversa nova, não vinda de template, cuja 1ª mensagem é só um cumprimento
    # 08/12/2026: quem chegou por indicação fica com o modelo, que já se apresenta citando quem indicou
    if (len(historico) == 1 and not conv.get("template_origem") and conv.get("origem") not in ("disparo", "passagem", "indicacao")
            and abertura.e_saudacao_solta(texto_lead)):
        return _responder_abertura(ref, conv, mt, texto_lead)
    log.info("abertura fixa não aplicada: turnos=%d origem=%r template_origem=%r saudacao=%s texto=%r", len(historico), conv.get("origem"),
             conv.get("template_origem"), abertura.e_saudacao_solta(texto_lead), texto_lead[:60])

    if conv.get("teste") or _e_numero_teste(conv.get("contato", "")):
        escrita_real = _escreve_no_tisaude(conv.get("contato", ""))
        if not escrita_real:
            ts = TiSaudeSimulado()                  # lê a agenda real, não grava nada
        # normaliza a conversa de teste (pode ter nascido antes do cadastro do número): frente da IA e status conversável
        norm = {"teste": True, "tisaude_simulado": not escrita_real}
        if conv.get("frente") not in FRENTES_IA:
            norm["frente"] = "leads_perdidos"
        if conv.get("status") in ("Orientado à recepção", "Encaminhado à recepção", None):
            norm["status"] = "Em conversa"
        conv.update(norm)
        ref.set(norm, merge=True)
    videos_pendentes: list[str] = []   # o vídeo vai DEPOIS dos balões de texto (ordem das atendentes); a ferramenta só agenda
    imagens_pendentes: list[str] = []  # idem para as fotos de antes e depois (chave = doença)
    ctx = ferramentas_ia.Contexto(
        conversa=conv, telefone=conv["contato"], tisaude=ts, viacep=transcricao.viacep,
        enviar_video=lambda v: (videos_pendentes.append(v), "adiado-para-depois-dos-baloes")[1],
        enviar_imagem=lambda d: (imagens_pendentes.append(d), "adiado-para-depois-dos-baloes")[1],
        avisar_recepcao=lambda motivo, resumo: _avisar_recepcao(mt, conv, motivo, resumo),
        atualizar=lambda campos: _atualizar_conversa(ref, conv, campos),
        gravar_indicacao=lambda dados: indicacoes.registrar(db, conv, **dados),
    )
    frente = conv.get("frente") or "leads_perdidos"
    if frente not in ("leads_perdidos",):
        frente = "leads_perdidos"  # única frente ativa no piloto
    _pre_verificar_paciente(ref, conv, ts)   # consulta o TI Saúde pelo código, poupando uma chamada do modelo
    res = mot.responder(frente, conv, historico, ctx)
    _registrar_chamada(p.conversa_id, res, time.time() - inicio)
    if isinstance(ts, TiSaudeSimulado) and ts.simulados:
        ref.set({"simulacoes_tisaude": firestore.ArrayUnion(ts.simulados)}, merge=True)
    if res.refusal:
        ref.set({"revisar": True, "revisar_motivo": "modelo recusou responder"}, merge=True)
        return {"ok": True, "enviado": 0, "refusal": True}

    # ritmo humano: espera antes do 1º balão, DESCONTANDO o que a geração já levou (14/10: a clínica achou lento;
    # a geração sozinha leva 5–30 s, então na prática a espera extra só existe quando o modelo respondeu muito rápido)
    if SIMULAR_DELAY:
        time.sleep(max(0.0, motor.delay_humano(fora_horario=not _horario_comercial()) - (time.time() - inicio)))
    if ref.get().to_dict().get("debounce_versao") != p.versao and not ctx.encerrar and not _so_eu_respondo(ref, ultimo_wamid, p.versao):
        log.info("mensagem nova chegou durante a geração; resposta descartada (conversa %s)", p.conversa_id)
        return {"ok": True, "ignorado": "regerar"}   # mídia só é marcada como enviada depois do envio real (_atualizar_conversa)
    # 04/12/2026: se esta resposta já ENCERROU a conversa (encaminhou à recepção ou registrou opt-out), ela sai mesmo com mensagem nova:
    # a conversa está fechada, a tarefa seguinte é ignorada e o lead ficaria sem o aviso da passagem (caso real de 04/12)
    descartar = _outra_resposta_assumiu(ref, conv, p.versao, ctx.encerrar, lido_em)
    if descartar:   # 11/12/2026 (caso Ronaldo): duas respostas em paralelo; só a primeira envia e faz a passagem
        log.info("resposta descartada antes do envio (conversa %s): %s", p.conversa_id, descartar)
        return {"ok": True, "ignorado": descartar}

    # Regra da clínica (15/10/2026): no máximo 3 envios seguidos, contando fotos e vídeos. Com mídia, a ordem é
    # 1º balão (anuncia) → mídia → resto do texto. Sem mídia: até 3 balões.
    # 06/11/2026: no máximo 2 ARQUIVOS seguidos (vídeo ou imagem); o excedente é descartado e fica para quando o lead pedir.
    baloes = [b for b in (referencias.resolver(b) for b in res.baloes) if b]
    if any(silencio.MARCA_SEM_RESPOSTA.match(b) for b in baloes):   # 13/11/2026: o modelo decidiu não responder (despedida, reação)
        baloes = [b for b in baloes if not silencio.MARCA_SEM_RESPOSTA.match(b)]
        log.info("modelo escolheu não responder (conversa %s); balões restantes: %d", p.conversa_id, len(baloes))
    limite_arquivos = MAX_ARQUIVOS_REFERENCIAS if "antonella_tosti" in videos_pendentes else MAX_ARQUIVOS_SEGUIDOS
    if len(videos_pendentes) + len(imagens_pendentes) > limite_arquivos:
        log.warning("mais de %d arquivos numa resposta (vídeos=%s imagens=%s); descartando o excedente", limite_arquivos, videos_pendentes, imagens_pendentes)
        del videos_pendentes[limite_arquivos:]
        del imagens_pendentes[max(0, limite_arquivos - len(videos_pendentes)):]
    n_midia = len(videos_pendentes) + len(imagens_pendentes)
    max_texto = max(1, 3 - n_midia)
    if len(baloes) > max_texto:
        baloes = baloes[:max_texto - 1] + ["\n\n".join(baloes[max_texto - 1:])]
    baloes = motor.limitar_emojis(baloes)                              # 15/10/2026: no máximo 1 emoji por resposta
    enviados = 0

    def _balao(texto: str, pausa: bool) -> None:
        nonlocal enviados
        if pausa and ultimo_wamid:
            try:
                mt.mostrar_digitando(ultimo_wamid)   # pontinhos de novo entre um balão e outro
            except Exception:
                pass
        if pausa and SIMULAR_DELAY:
            time.sleep(min(2.0, 0.5 + len(texto) / 100))  # "digitando" proporcional ao tamanho (teto 2 s)
        wamid = mt.enviar_texto(destino(conv), texto)
        ref.collection("mensagens").document(wamid).set({
            "direcao": "celeste", "tipo": "text", "texto": texto, "modelo": res.modelo, "lido_em": lido_em,
            "recebido_em": datetime.now(timezone.utc), "gravado_em": firestore.SERVER_TIMESTAMP})
        enviados += 1

    def _midia() -> None:
        nonlocal enviados
        for v in videos_pendentes:
            if SIMULAR_DELAY:
                time.sleep(2.0)
            try:
                _enviar_video(mt, ref, conv, v); enviados += 1
                ref.set({"videos_enviados": firestore.ArrayUnion([v])}, merge=True)
            except Exception as e:
                log.warning("vídeo %s não enviado: %s", v, e)
        for d in imagens_pendentes:
            if SIMULAR_DELAY:
                time.sleep(1.5)
            try:
                grupo, slug, arquivo = d.split(":", 2)
                enviados += _enviar_foto(mt, ref, conv, grupo, slug, arquivo)
                campo = "imagens_referencia_enviadas" if grupo == "referencia" else "fotos_enviadas"
                ref.set({campo: firestore.ArrayUnion([arquivo])}, merge=True)
            except Exception as e:
                log.warning("antes e depois %s não enviado: %s", d, e)

    # 21/12/2026 (caso real, final 2299): o lead escreveu depois do 1º balão; a tarefa da mensagem nova leu o histórico sem os
    # balões 2 e 3 (ainda saindo) e repetiu o assunto deles. A marca avisa a tarefa seguinte para esperar (_esperar_envio_em_andamento).
    if len(baloes) + n_midia > 1:
        ref.set({"enviando_ate": datetime.now(timezone.utc) + timedelta(seconds=ENVIO_EM_ANDAMENTO_S)}, merge=True)
    try:
        if baloes:
            _balao(baloes[0], False)
        _midia()
        for texto in baloes[1:]:
            _balao(texto, True)
    finally:
        if len(baloes) + n_midia > 1:
            ref.set({"enviando_ate": firestore.DELETE_FIELD}, merge=True)
    if n_midia:   # vídeos e fotos são gravados por outras funções: recebem o mesmo carimbo da resposta
        _carimbar_lido_em(ref, lido_em)
    if conv.get("status") == "Encaminhado à recepção" and ctx.encerrar and getattr(mt, "nome", "meta") == "mktzap":
        _passar_para_equipe_mktzap(ref, conv, mt)   # 25/11/2026: no MarketZap a passagem é a mudança de setor, não o botão
    elif conv.get("status") == "Encaminhado à recepção" and ctx.encerrar:
        rec = config.parametros()["ia"]["recepcao"]
        try:
            wamid = mt.enviar_botao_url(destino(conv), rec["botao_texto"], rec["botao_rotulo"], rec["link_wa"])
            ref.collection("mensagens").document(wamid).set({
                "direcao": "celeste", "tipo": "interactive", "texto": f"{rec['botao_texto']}\n[botão: {rec['botao_rotulo']} → {rec['link_wa']}]",
                "recebido_em": datetime.now(timezone.utc), "gravado_em": firestore.SERVER_TIMESTAMP})
            enviados += 1
        except Exception as e:
            log.warning("botão da recepção não enviado: %s", e)
    if enviados and not conv.get("primeira_msg_celeste_em"):
        ref.set({"primeira_msg_celeste_em": firestore.SERVER_TIMESTAMP}, merge=True)
    if baloes:
        ref.set({"ultima": {"texto": baloes[-1][:160], "direcao": "celeste", "tipo": "text", "em": datetime.now(timezone.utc)}}, merge=True)
    fim = {"pendente_resposta": False, "total_msgs_celeste": firestore.Increment(enviados), "custo_usd": firestore.Increment(res.custo_usd),
           "aberta": conv.get("aberta", True) and not ctx.encerrar}
    if enviados:
        fim["ultima_msg_celeste_em"] = firestore.SERVER_TIMESTAMP
    else:   # 13/11/2026: o modelo escolheu não responder; nada foi enviado
        fim.update({"sem_resposta_em": datetime.now(timezone.utc), "sem_resposta_motivo": "o modelo escolheu não responder"})
    ref.set(fim, merge=True)
    _espelhar_lead(conv)
    if ctx.encerrar and conv.get("opt_out") and conv.get("status") == "Não quer (opt-out)":
        _finalizar_no_mktzap(ref, conv, mt)   # 08/12/2026: a Celeste registrou o "não quero" (registrar_opt_out) nesta resposta
    elif ctx.encerrar and conv.get("status") == STATUS_JA_AGENDADA:
        _finalizar_no_mktzap(ref, conv, mt, "finalizar_ja_agendada", "consulta já agendada")   # 10/12/2026 (caso Gabriel)
    elif conv.get("status") == "Achou caro" and enviados:
        # 14/12/2026 (clínica): achou caro → a Celeste se despede e fecha o atendimento no MarketZap como "Insucesso".
        # A conversa dela segue aberta: se o lead voltar a escrever, ela responde; em 30 dias a esteira procura de novo.
        _finalizar_no_mktzap(ref, conv, mt, "finalizar_achou_caro", "lead achou caro")
    elif conv.get("status") in _status_fora_do_perfil() and enviados:
        # 16/12/2026 (clínica): "Está em outra clínica" e "Mora em outro Estado" → depois da despedida a caixinha fecha (Insucesso).
        # O lead segue na esteira (recontato em 90 dias); o template abre um atendimento novo.
        _finalizar_no_mktzap(ref, conv, mt, "finalizar_fora_do_perfil", f"fora do perfil: {conv.get('status')}")
    elif conv.get("status") == "Não é lead":
        # 16/12/2026 (clínica, caso da barbearia com robô): "Não é lead" (empresa, fornecedor, engano) → a caixinha fecha no MarketZap
        # na hora, com ou sem balão de despedida. A conversa da Celeste já fica fechada e fora dos lembretes e da esteira.
        _finalizar_no_mktzap(ref, conv, mt, "finalizar_nao_e_lead", "não é lead")
    return {"ok": True, "enviado": enviados, "modelo": res.modelo, "custo_usd": round(res.custo_usd, 5)}


ENVIO_EM_ANDAMENTO_S = 60   # validade da marca `enviando_ate` (se a tarefa morrer no meio do envio, a marca caduca sozinha)


def _esperar_envio_em_andamento(ref, conv: dict, maximo_s: float = 45.0) -> None:
    """Outra tarefa está no meio do envio dos balões desta conversa: espera terminar, para o histórico desta resposta já ter
    tudo o que a Celeste disse. Sem isso, duas respostas seguidas repetem o mesmo assunto (caso real de 19/12/2026)."""
    ate = conv.get("enviando_ate")
    inicio = time.time()
    while ate and ate > datetime.now(timezone.utc) and time.time() - inicio < maximo_s:
        time.sleep(1.0)
        ate = (ref.get().to_dict() or {}).get("enviando_ate")
    if time.time() - inicio >= 1.0:
        log.info("conversa %s: esperou %.0f s o envio da resposta anterior", conv.get("id"), time.time() - inicio)


def _responder_resposta_automatica(ref, conv: dict, mt, ja_conversou: bool, texto_lead: str) -> dict:
    """21/12/2026 (clínica): o lead "respondeu" com a mensagem automática do WhatsApp Business dele. Nenhuma resposta sai.
    Nunca escreveu nada de verdade → status "Não é lead", conversa fechada, fora dos lembretes e da esteira, e o atendimento é
    finalizado no MarketZap. Já tinha conversado (é lead; só o aparelho responde sozinho) → a conversa fica como estava."""
    agora = datetime.now(timezone.utc)
    campos = {"pendente_resposta": False, "sem_resposta_em": agora, "sem_resposta_motivo": "resposta automática do WhatsApp do contato"}
    if ja_conversou:
        ref.set(campos, merge=True)
        log.info("resposta automática ignorada (conversa %s; o contato já conversou antes): %r", conv.get("id"), texto_lead[:80])
        return {"ok": True, "enviado": 0, "sem_resposta": "resposta automática"}
    campos.update({"status": "Não é lead", "aberta": False, "nao_lead": True, "nao_lead_em": agora, "nao_lead_motivo": "só resposta automática",
                   "horarios_oferecidos": []})
    _atualizar_conversa(ref, conv, campos)
    _espelhar_lead(conv)
    _finalizar_no_mktzap(ref, conv, mt, "finalizar_nao_e_lead", "não é lead (só resposta automática)")
    log.info("resposta automática: conversa %s marcada como Não é lead: %r", conv.get("id"), texto_lead[:80])
    return {"ok": True, "enviado": 0, "sem_resposta": "resposta automática", "status": "Não é lead"}


def _outra_resposta_assumiu(ref, conv: dict, versao: str, encerra: bool, desde: datetime) -> str | None:
    """11/12/2026 (caso Ronaldo): o lead mandou "Cicatribem" e, 5 s depois, "Dois frasco". Cada mensagem abriu uma tarefa; as duas
    geraram ao mesmo tempo, as duas encaminharam, e ele recebeu o aviso da passagem duas vezes (e o atendimento foi transferido duas
    vezes). A 1ª não foi descartada por causa da regra de 04/12 (quem encerra envia mesmo com mensagem nova) e a 2ª só conferiu se a
    conversa estava aberta ao COMEÇAR. Agora a conferência se repete logo antes do envio, numa transação:
    - a conversa saiu do modo IA durante a geração (outra resposta passou para a equipe, ou alguém assumiu pelo painel): não envia;
    - esta resposta encerra e outra já encerrou depois que esta começou: não envia (quem encerra primeiro deixa a marca `encerramento`);
    - esta resposta não encerra, mas a conversa foi fechada por outra durante a geração: não envia.
    Devolve o motivo do descarte ou None (pode enviar). Na dúvida (erro na transação), envia."""
    agora = datetime.now(timezone.utc)

    @firestore.transactional
    def _tx(tx) -> str | None:
        d = ref.get(transaction=tx).to_dict() or {}
        if d.get("modo", "ia") != "ia":
            return "conversa saiu do modo IA durante a geração"
        enc = d.get("encerramento") or {}
        em = enc.get("em")
        if encerra:
            if enc.get("versao") and enc.get("versao") != versao and em and em >= desde:
                return "outra resposta já encerrou a conversa"
            tx.set(ref, {"encerramento": {"versao": versao, "em": agora}}, merge=True)
        elif not d.get("aberta", True) and conv.get("aberta", True):
            return "conversa encerrada por outra resposta durante a geração"
        return None

    try:
        return _tx(db.transaction())
    except Exception as e:   # noqa: BLE001  — na dúvida, envia (melhor duplicar que deixar o lead sem o aviso)
        log.warning("conferência antes do envio falhou (conversa %s): %s", ref.id, e)
        return None


def _reivindicar_resposta(ref, ultimo_wamid: str | None, versao: str, validade_s: int = 600) -> bool:
    """10/12/2026 (caso Simone): 'Sim' e 'Quero ver o vídeo' com 2 s de diferença geraram duas tarefas; a primeira passou pela checagem
    de versão antes do clique chegar, leu o histórico depois dele e as duas mandaram vídeo e texto. Agora cada mensagem do lead é
    respondida por UMA tarefa: quem chega primeiro marca (transação) e outra versão desiste. A mesma versão (nova tentativa da
    mesma tarefa) passa; a marca vence em `validade_s`."""
    if not ultimo_wamid:
        return True
    agora = datetime.now(timezone.utc)

    @firestore.transactional
    def _tx(tx) -> bool:
        atual = (ref.get(transaction=tx).to_dict() or {}).get("respondendo") or {}
        em = atual.get("em")
        if (atual.get("wamid") == ultimo_wamid and atual.get("versao") != versao
                and em and (agora - em).total_seconds() < validade_s):
            return False
        tx.set(ref, {"respondendo": {"wamid": ultimo_wamid, "versao": versao, "em": agora}}, merge=True)
        return True

    try:
        return _tx(db.transaction())
    except Exception as e:   # noqa: BLE001  — na dúvida, responde (melhor duplicar que deixar o lead sem resposta)
        log.warning("reivindicação da resposta falhou (conversa %s): %s", ref.id, e)
        return True


def _so_eu_respondo(ref, ultimo_wamid: str | None, versao: str) -> bool:
    """16/12/2026 (caso final 1500): lead novo mandou duas mensagens seguidas. A tarefa do /novo-lead leu as duas e marcou a última
    como "respondendo"; a tarefa da 2ª mensagem chegou, viu a marca e desistiu; a 1ª, ao terminar, viu a versão trocada e descartou
    a resposta "para a outra responder". Ninguém respondeu. A versão trocada só justifica o descarte se existe mensagem do lead que
    esta resposta NÃO leu: se a última mensagem dele ainda é a que esta tarefa marcou, a outra tarefa desistiu (ou vai desistir) e
    esta resposta é a única. Na dúvida (erro), não descarta: melhor responder que deixar o lead sem resposta."""
    if not ultimo_wamid:
        return False
    try:
        marca = (ref.get().to_dict() or {}).get("respondendo") or {}
        if marca.get("wamid") != ultimo_wamid or marca.get("versao") != versao:
            return False
        ultima = None
        for doc in ref.collection("mensagens").order_by("recebido_em").stream():
            m = doc.to_dict() or {}
            if m.get("direcao") == "lead" and not (m.get("tipo") == "reaction" and not (m.get("texto") or "").strip()):
                ultima = doc.id
        return ultima == ultimo_wamid
    except Exception as e:   # noqa: BLE001
        log.warning("conferência da resposta única falhou (conversa %s): %s", ref.id, e)
        return True


def _responder_o_que_chegou_durante_o_botao(ref, p: Pedido, lido_em: datetime, r: dict) -> dict:
    """10/12/2026 (caso Mari): o lead tocou 'Quero ver o vídeo' e, segundos depois, perguntou o endereço. A pergunta chegou enquanto
    o vídeo e o texto fixo saíam, ficou ANTES do texto na ordem e nunca foi respondida (as respostas fixas não marcavam `lido_em`).
    Agora elas marcam, e o que chegou durante o envio é reposicionado e respondido pelo modelo na hora."""
    _carimbar_lido_em(ref, lido_em)
    if not _reposicionar_nao_lidas(ref):
        return r
    atual = (ref.get().to_dict() or {}).get("debounce_versao") or p.versao
    seguinte = responder(Pedido(conversa_id=p.conversa_id, versao=atual))
    return {**r, "depois_do_botao": seguinte}


def _cfg_atendimento() -> dict:
    cfg = dict(config.parametros()["ia"])
    cfg.update(db.collection("config").document("atendimento").get().to_dict() or {})
    return cfg


def _e_numero_teste(contato: str) -> bool:
    return contato in {str(n) for n in (_cfg_atendimento().get("numeros_teste") or [])}


def _escreve_no_tisaude(contato: str) -> bool:
    """Número de teste autorizado a agendar DE VERDADE no TI Saúde (lista `numeros_teste_escrita_real`); os demais testes só simulam."""
    return contato in {str(n) for n in (_cfg_atendimento().get("numeros_teste_escrita_real") or [])}


class PedidoModo(BaseModel):
    conversa_id: str
    modo: str          # "humano" | "ia"


@app.post("/aquecer-cache")
def aquecer_cache():
    """Keep-alive do cache do prompt fixo (chamado pelo job celeste-aquecer-cache a cada 50 min)."""
    if not config.parametros()["modelos"].get("aquecer_cache", True):
        return {"ok": True, "ignorado": "modelos.aquecer_cache = false"}
    mot, _, _ = _svc()
    saida = []
    for frente in FRENTES_IA:
        try:
            r = mot.aquecer(frente)
            saida.append(r)
            db.collection("custos_diarios").document(datetime.now(ZoneInfo(config.FUSO)).strftime("%Y-%m-%d")).set(
                {"aquecer_cache_usd": firestore.Increment(r["custo_usd"]), "aquecer_cache_vezes": firestore.Increment(1)}, merge=True)
        except Exception as e:
            log.warning("aquecer cache (%s) falhou: %s", frente, e)
            saida.append({"frente": frente, "erro": str(e)[:200]})
    log.info("aquecer cache: %s", saida)
    return {"ok": True, "resultado": saida}


@app.post("/modo")
def mudar_modo(p: PedidoModo):
    """'humano' pausa a Celeste nesta conversa (a equipe responde pelo painel); 'ia' devolve para ela."""
    if p.modo not in ("humano", "ia"):
        raise HTTPException(400, "modo inválido")
    ref = db.collection("conversas").document(p.conversa_id)
    if not ref.get().exists:
        raise HTTPException(404, "conversa não existe")
    ref.set({"modo": p.modo, "modo_alterado_em": firestore.SERVER_TIMESTAMP, "aberta": True}, merge=True)
    return {"ok": True, "modo": p.modo}


class PedidoEnviar(BaseModel):
    conversa_id: str
    texto: str
    autor: str = "equipe"


@app.post("/enviar")
def enviar_humano(p: PedidoEnviar):
    """Texto livre enviado por uma pessoa da equipe (conversa em modo humano; só dentro da janela de 24 h do WhatsApp)."""
    texto = (p.texto or "").strip()
    if not texto:
        raise HTTPException(400, "texto vazio")
    ref = db.collection("conversas").document(p.conversa_id)
    conv = ref.get().to_dict()
    if not conv:
        raise HTTPException(404, "conversa não existe")
    if conv.get("modo") != "humano":
        raise HTTPException(400, "libere a conversa para humano antes de enviar")
    _, mt, _ = _svc()
    mt = canal.para_conversa(conv, mt)
    try:
        wamid = mt.enviar_texto(destino(conv), texto)
    except Exception as e:
        fora = "131047" in str(e)
        raise HTTPException(400, "fora da janela de 24 h: a pessoa precisa escrever de novo antes" if fora else f"falha ao enviar: {str(e)[:160]}")
    ref.collection("mensagens").document(wamid).set({
        "direcao": "humano", "tipo": "text", "texto": texto, "autor": p.autor,
        "recebido_em": datetime.now(timezone.utc), "gravado_em": firestore.SERVER_TIMESTAMP})
    ref.set({"ultima": {"texto": texto[:160], "direcao": "humano", "tipo": "text", "em": datetime.now(timezone.utc)},
             "ultima_msg_humano_em": firestore.SERVER_TIMESTAMP, "pendente_resposta": False}, merge=True)
    return {"ok": True, "wamid": wamid}


class PedidoLembrete(BaseModel):
    conversa_id: str


@app.post("/lembrete")
def lembrete(p: PedidoLembrete):
    """Retomada no mesmo dia (chamada pelo job de lembretes): texto fixo por etapa, como as atendentes fazem. Sem modelo."""
    ref = db.collection("conversas").document(p.conversa_id)
    conv = ref.get().to_dict()
    if not conv:
        raise HTTPException(404, "conversa não existe")
    if not conv.get("aberta") or conv.get("modo", "ia") != "ia" or conv.get("opt_out"):
        raise HTTPException(400, "conversa fechada, em modo humano ou opt-out")
    if conv.get("frente") not in FRENTES_IA or not (_pode_responder(conv.get("contato", "")) or _liberada(conv)):
        raise HTTPException(400, "fora do modo de atendimento atual (lembrete só para quem a Celeste pode responder)")
    if not (conv.get("primeira_msg_celeste_em") or conv.get("ultimo_template_em")):
        raise HTTPException(400, "a Celeste ainda não conversou nesta conversa")
    if (conv.get("ultima") or {}).get("direcao") not in ("celeste", "template"):
        raise HTTPException(400, "a última mensagem não é da Celeste")
    n = int(conv.get("lembretes_enviados") or 0) + 1
    etapa = lembretes_texto.etapa(conv)   # 10/11/2026: gravada na conversa para o 2º lembrete herdar
    texto = lembretes_texto.texto_lembrete(conv, n)
    _, mt, _ = _svc()
    mt = canal.para_conversa(conv, mt)
    if _bloqueio_mktzap(ref, conv, mt):
        raise HTTPException(400, "MarketZap: atendimento fechado ou fora do setor da Celeste")
    wamid = mt.enviar_texto(destino(conv), texto)
    agora = datetime.now(timezone.utc)
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "text", "texto": texto, "modelo": "script", "lembrete": n,
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    ref.set({"lembretes_enviados": n, "ultimo_lembrete_em": agora, "lembrete_etapa": etapa,
             "ultima": {"texto": texto[:160], "direcao": "celeste", "tipo": "text", "em": agora},
             "ultima_msg_celeste_em": firestore.SERVER_TIMESTAMP}, merge=True)
    log.info("lembrete %s (%s) enviado à conversa %s", n, etapa, p.conversa_id)
    return {"ok": True, "enviado": 1, "lembrete": n, "etapa": etapa, "custo_usd": 0.0}


class PedidoAviso(BaseModel):
    conversa_id: str


@app.post("/aviso")
def aviso_recebimento(p: PedidoAviso):
    """Acionado pelo painel: envia o aviso de recebimento (texto puro) à conversa, dentro da janela de 24 h."""
    ref = db.collection("conversas").document(p.conversa_id)
    conv = ref.get().to_dict()
    if not conv:
        raise HTTPException(404, "conversa não existe")
    texto = config.parametros()["ia"]["recepcao"]["aviso_recebimento_texto"]
    _, mt, _ = _svc()
    mt = canal.para_conversa(conv, mt)
    try:
        wamid = mt.enviar_texto(destino(conv), texto)
    except Exception as e:
        fora = "131047" in str(e)
        raise HTTPException(400, "fora da janela de 24 h: a pessoa precisa escrever de novo antes" if fora else f"falha ao enviar: {str(e)[:160]}")
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "text", "modelo": "automatico (aviso de recebimento)", "texto": texto,
        "recebido_em": datetime.now(timezone.utc), "gravado_em": firestore.SERVER_TIMESTAMP})
    ref.set({"ultima": {"texto": texto[:160], "direcao": "celeste", "tipo": "text", "em": datetime.now(timezone.utc)},
             "pendente_resposta": False, "aviso_recebimento_em": datetime.now(timezone.utc),
             "avisos_recebimento": firestore.Increment(1)}, merge=True)
    return {"ok": True, "wamid": wamid}


class PedidoOrientar(BaseModel):
    conversa_id: str


@app.post("/orientar")
def orientar_manual(p: PedidoOrientar):
    """Acionado pelo painel: envia a orientação + botão da recepção agora, ignorando o intervalo de 24 h entre repetições."""
    ref = db.collection("conversas").document(p.conversa_id)
    conv = ref.get().to_dict()
    if not conv:
        raise HTTPException(404, "conversa não existe")
    conv["id"] = p.conversa_id
    r = _orientar_recepcao(ref, conv, forcar=True)
    if not r.get("ok"):
        raise HTTPException(400, r.get("erro", "não foi possível enviar"))
    return r


def _orientar_recepcao(ref, conv: dict, forcar: bool = False) -> dict:
    """Quem não está na base de leads recebe, uma vez por conversa, a orientação + botão 'Falar com Recepção'. Sem IA, sem custo."""
    rec = config.parametros()["ia"]["recepcao"]
    if conv.get("canal") == "mktzap":   # 25/11/2026: no número oficial a Celeste não orienta ninguém (a recepção está lá)
        ref.set({"pendente_resposta": False}, merge=True)
        return {"ok": True, "ignorado": "conversa do MarketZap: sem orientação à recepção"}
    cfg = _cfg_atendimento()
    automatico = cfg.get("orientar_automatico", rec.get("orientar_nao_leads", False))
    if not forcar and not automatico:
        ref.set({"pendente_resposta": False, "sem_frente_ignorado": True}, merge=True)
        return {"ok": True, "ignorado": "sem frente; orientação automática desligada (use o botão no painel)"}
    ultimo = conv.get("orientado_recepcao_em")
    intervalo = timedelta(hours=float(rec.get("orientacao_intervalo_horas") or 24))
    if not forcar and ultimo and datetime.now(timezone.utc) - ultimo < intervalo:
        ref.set({"pendente_resposta": False}, merge=True)
        return {"ok": True, "ignorado": "sem frente; já orientado nas últimas horas"}
    _, mt, _ = _svc()
    try:
        wamid = mt.enviar_botao_url(destino(conv), rec["orientacao_texto"], rec["botao_rotulo"], rec["link_wa"])
    except Exception as e:
        log.warning("orientação à recepção não enviada (%s): %s", conv.get("id"), e)
        ref.set({"pendente_resposta": False}, merge=True)
        fora = "131047" in str(e) or "janela" in str(e).lower()
        return {"ok": False, "erro": "fora da janela de 24 h: a pessoa precisa escrever de novo antes" if fora else f"falha ao enviar: {str(e)[:160]}"}
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "interactive", "modelo": "manual (painel)" if forcar else "automatico",
        "texto": f"{rec['orientacao_texto']}\n[botão: {rec['botao_rotulo']} → {rec['link_wa']}]",
        "recebido_em": datetime.now(timezone.utc), "gravado_em": firestore.SERVER_TIMESTAMP})
    ref.set({"ultima": {"texto": rec["orientacao_texto"][:160], "direcao": "celeste", "tipo": "interactive", "em": datetime.now(timezone.utc)},
             "pendente_resposta": False, "status": "Orientado à recepção", "orientado_recepcao_em": datetime.now(timezone.utc),
             "orientacoes_enviadas": firestore.Increment(1),
             "ultima_msg_celeste_em": firestore.SERVER_TIMESTAMP, "total_msgs_celeste": firestore.Increment(1)}, merge=True)
    return {"ok": True, "enviado": 1, "orientado_recepcao": True}


def primeiro_nome_conversa(conv: dict, padrao: str = "") -> str:
    """Nome usado nas mensagens fixas: o que o lead disse (registrar_nome) ou o 1º do cadastro, só se for nome de pessoa
    (13/11/2026: perfil "Deus É Fiel"); senão `padrao`."""
    return nomes.nome_para_chamar(conv) or padrao.title()


def _acao_botao_t1(ref, ultimo_wamid: str | None) -> str | None:
    """Se a última mensagem do lead foi um botão do fluxo do T1, devolve a ação determinística ('agora_nao' | 'sair'); senão None."""
    if not ultimo_wamid:
        return None
    m = ref.collection("mensagens").document(ultimo_wamid).get().to_dict() or {}
    return classificar_botao_t1(m.get("botao"), m.get("texto"))


def classificar_botao_t1(botao: str | None, texto: str | None) -> str | None:
    b = config.parametros().get("t1_botoes") or {}
    cand = {str(x or "").strip().casefold() for x in (botao, texto)}
    if cand & {x.casefold() for x in [b.get("sair_id"), b.get("sair_rotulo"), *(b.get("sair_outros_rotulos") or [])] if x}:
        return "sair"
    if cand & {x.casefold() for x in [b.get("encerrar_rotulo"), *(b.get("encerrar_outros_rotulos") or [])] if x}:
        return "encerrar"
    if b.get("agora_nao", "").casefold() in cand:
        return "agora_nao"
    if b.get("quero_video", "").casefold() in cand:
        return "quero_video"
    return None


def _responder_agora_nao(ref, conv: dict, mt: meta.Meta) -> dict:
    """Lead tocou 'Agora não' (T2r, T3, T2 antigo): acolhimento fixo, sem pedir motivo e sem botão de saída (clínica, 06/11/2026); status 'Agora não'. Sem modelo."""
    b = config.parametros()["t1_botoes"]
    nome = primeiro_nome_conversa(conv)
    texto = b["agora_nao_texto"].replace(", {nome}", f", {nome}" if nome else "").replace("{nome}", nome)
    wamid = mt.enviar_texto(destino(conv), texto)
    agora = datetime.now(timezone.utc)
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "text", "texto": texto, "modelo": "fluxo T1",
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    campos = {"status": "Agora não", "agora_nao_em": agora, "pendente_resposta": False,
              "ultima": {"texto": texto[:160], "direcao": "celeste", "tipo": "text", "em": agora}, "ultima_msg_celeste_em": firestore.SERVER_TIMESTAMP}
    conv.update(campos); ref.set(campos, merge=True)
    _espelhar_lead(conv)
    return {"ok": True, "enviado": 1, "fluxo": "t1_agora_nao"}


def video_do_template(ref) -> str:
    """Vídeo prometido pelo último template da conversa (templates_texto: `video_botao`); padrão: dra_luciana."""
    from celeste.jobs import templates_texto
    tpls = [m.to_dict() or {} for m in ref.collection("mensagens").where("direcao", "==", "template").stream()]
    tpls.sort(key=lambda m: m.get("recebido_em") or datetime.min.replace(tzinfo=timezone.utc))
    codigo = tpls[-1].get("codigo") if tpls else None
    return (templates_texto.TEMPLATES.get(codigo) or {}).get("video_botao") or "dra_luciana"


def _responder_quero_video(ref, conv: dict, mt: meta.Meta) -> dict:
    """Lead tocou 'Quero ver o vídeo' (T2, 29/10/2026): o vídeo do template e um texto fixo. Sem modelo."""
    b = config.parametros()["t1_botoes"]
    chave = video_do_template(ref)
    enviados = 0
    for tentativa in range(len(ESPERAS_JANELA_MKTZAP) + 1):
        try:
            _enviar_video(mt, ref, conv, chave); enviados += 1
            ref.set({"videos_enviados": firestore.ArrayUnion([chave])}, merge=True)
            break
        except Exception as e:   # noqa: BLE001
            if "janela" in str(e).lower() and tentativa < len(ESPERAS_JANELA_MKTZAP):
                log.info("vídeo %s do botão recusado pela janela (conversa %s); nova tentativa em %ss", chave, conv.get("id"), ESPERAS_JANELA_MKTZAP[tentativa])
                time.sleep(ESPERAS_JANELA_MKTZAP[tentativa])
                continue
            log.warning("vídeo %s do botão não enviado (conversa %s): %s", chave, conv.get("id"), e)
            ref.set({"revisar": True, "revisar_motivo": f"lead pediu o vídeo {chave} e o envio falhou"}, merge=True)
            break
    if SIMULAR_DELAY:
        time.sleep(4.0)   # o vídeo chega antes do texto
    texto = b["quero_video_texto"]
    wamid = mt.enviar_texto(destino(conv), texto)
    agora = datetime.now(timezone.utc)
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "text", "texto": texto, "modelo": "fluxo T2",
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    enviados += 1
    campos = {"status": "Em conversa", "pendente_resposta": False,
              "ultima": {"texto": texto[:160], "direcao": "celeste", "tipo": "text", "em": agora}, "ultima_msg_celeste_em": firestore.SERVER_TIMESTAMP}
    conv.update(campos); ref.set(campos, merge=True)
    _espelhar_lead(conv)
    return {"ok": True, "enviado": enviados, "fluxo": "t2_quero_video", "video": chave}


def _acao_botao_consulta(ref, ultimo_wamid: str | None) -> str | None:
    """Se a última mensagem do lead foi o botão 'Confirmar presença' dos lembretes da consulta, devolve 'confirmar_presenca'."""
    if not ultimo_wamid:
        return None
    m = ref.collection("mensagens").document(ultimo_wamid).get().to_dict() or {}
    return classificar_botao_consulta(m.get("botao"), m.get("texto"))


def classificar_botao_consulta(botao: str | None, texto: str | None) -> str | None:
    b = config.parametros().get("consulta_botoes") or {}
    cand = {str(x or "").strip().casefold() for x in (botao, texto)}
    if b.get("confirmar", "").casefold() in cand:
        return "confirmar_presenca"
    return None   # "Preciso remarcar" vai para o modelo: a Celeste consulta o agendamento e reagenda pela conversa


def _responder_confirmar_presenca(ref, conv: dict, mt: meta.Meta) -> dict:
    """Lead tocou 'Confirmar presença' (C48/C24): status Confirmado no TI Saúde, agradecimento fixo e vídeo do profissional. Sem modelo.
    Aprovado pela clínica em 26/10/2026."""
    from celeste.jobs.rotinas_consulta import formatar_dia, formatar_hora
    p = config.parametros()
    b = p["consulta_botoes"]
    ag = dict(conv.get("agendamento") or {})
    ida = conv.get("id_agendamento_tisaude")
    simulado = bool(conv.get("teste") or _e_numero_teste(conv.get("contato", ""))) and not _escreve_no_tisaude(conv.get("contato", ""))
    ts = TiSaudeSimulado() if simulado else _svc()[2]
    gravou = False
    if ida:
        try:
            ts.confirmar_presenca(int(ida))
            gravou = True
        except Exception as e:   # noqa: BLE001
            log.warning("confirmar presença no TI Saúde falhou (conversa %s, agendamento %s): %s", conv.get("id"), ida, e)
    nome = primeiro_nome_conversa(conv)
    try:
        dia = formatar_dia(date.fromisoformat(str(ag.get("data"))[:10]))
    except (TypeError, ValueError):
        dia = "o dia marcado"
    texto = b["confirmado_texto"].replace("{nome}", nome or "tudo bem").replace("{dia}", dia).replace("{hora}", formatar_hora(ag.get("hora", "")))
    agora = datetime.now(timezone.utc)
    wamid = mt.enviar_texto(destino(conv), texto)
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "text", "texto": texto, "modelo": "fluxo consulta",
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    enviados = 1
    chave = "confirmou_dra_luciana" if ag.get("profissional") == "dra_luciana" else "confirmou_dr_lucas"
    v = (p.get("videos_rotinas") or {}).get(chave)
    if v:
        try:
            wv = mt.enviar_video_link(destino(conv), v["url"])
            ref.collection("mensagens").document(wv).set({
                "direcao": "celeste", "tipo": "video", "texto": f"[vídeo: {chave} — {v['descricao']}]", "video": chave, "modelo": "fluxo consulta",
                "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
            enviados += 1
        except Exception as e:   # noqa: BLE001
            log.warning("vídeo de confirmação não enviado (conversa %s): %s", conv.get("id"), e)
    rot = dict(conv.get("rotinas_consulta") or {}); rot.update({"confirmado_em": agora, "confirmado_no_tisaude": gravou})
    ag["status"] = "Confirmado" if gravou else ag.get("status")
    campos = {"rotinas_consulta": rot, "agendamento": ag, "pendente_resposta": False,
              "ultima": {"texto": texto[:160], "direcao": "celeste", "tipo": "text", "em": agora}, "ultima_msg_celeste_em": firestore.SERVER_TIMESTAMP}
    if ida and not gravou:
        campos.update({"revisar": True, "revisar_motivo": "confirmação de presença não gravou no TI Saúde"})
    conv.update(campos); ref.set(campos, merge=True)
    return {"ok": True, "enviado": enviados, "fluxo": "consulta_confirmar", "tisaude": "simulado" if simulado else ("confirmado" if gravou else "falhou")}


def _responder_sair(ref, conv: dict, mt: meta.Meta, acao: str = "sair") -> dict:
    """Lead tocou 'Não quero continuar' (T1–T3) ou 'Pode encerrar' / 'Encerrar solicitação' (T4): despedida, opt-out, sai da esteira. Sem modelo."""
    b = config.parametros()["t1_botoes"]
    nome = primeiro_nome_conversa(conv)
    texto = (b["encerrar_texto"] if acao == "encerrar" else b["sair_texto"]).replace("{nome}", nome).replace("Tudo bem, .", "Tudo bem.")
    wamid = mt.enviar_texto(destino(conv), texto)
    agora = datetime.now(timezone.utc)
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "text", "texto": texto, "modelo": "fluxo T1",
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    campos = {"status": "Não quer (opt-out)", "opt_out": True, "opt_out_em": agora, "aberta": False, "pendente_resposta": False,
              "ultima": {"texto": texto[:160], "direcao": "celeste", "tipo": "text", "em": agora}, "ultima_msg_celeste_em": firestore.SERVER_TIMESTAMP}
    conv.update(campos); ref.set(campos, merge=True)
    _espelhar_lead(conv)
    _finalizar_no_mktzap(ref, conv, mt)
    return {"ok": True, "enviado": 1, "fluxo": "t1_sair"}


def _pre_verificar_paciente(ref, conv: dict, ts) -> None:
    """Antes da 1ª resposta, verifica pelo código se o número já é paciente no TI Saúde (evita uma chamada do modelo só para isso)."""
    if conv.get("paciente_verificado_em") or conv.get("id_paciente_tisaude"):
        return
    campos: dict = {"paciente_verificado_em": datetime.now(timezone.utc)}
    try:
        lista = ts.listar_por_celular(conv.get("contato", ""))
        if not lista:
            campos["paciente_tisaude_ausente"] = True
        elif len(lista) == 1:
            campos.update({"id_paciente_tisaude": lista[0]["id"], "paciente_tisaude_nome": lista[0].get("nome")})
        else:   # número compartilhado (família): só assume se o nome do lead bater com um único cadastro; senão a Celeste pergunta o CPF
            campos["pacientes_mesmo_numero"] = [{"id": p["id"], "nome": p.get("nome")} for p in lista[:10]]
            escolhido = tisaude.escolher_por_nome(lista, conv.get("nome") or "")
            if escolhido:
                campos.update({"id_paciente_tisaude": escolhido["id"], "paciente_tisaude_nome": escolhido.get("nome")})
    except Exception as e:
        log.warning("pré-verificação de paciente falhou: %s", e)
        return
    conv.update(campos)
    ref.set(campos, merge=True)


def _lead_contatado(contato: str) -> bool:
    """Lead da base que já recebeu ao menos um template da Celeste (passo > 0). 25/10/2026: em produção, só esses são atendidos;
    um lead da base que escreve antes de ser disparado é tratado como sem frente (orientação à recepção)."""
    doc = db.collection("leads").document(contato).get()
    return bool(doc.exists and int((doc.to_dict() or {}).get("passo") or 0) > 0)


def _liberada(conv: dict) -> bool:
    """Conversa fora da base que a Celeste atende mesmo assim: contato indicado por um lead (08/12/2026) ou liberado pela equipe
    (09/12/2026: campo `liberada_pela_equipe`, gravado a pedido da clínica junto com a frente da IA)."""
    return bool(conv.get("indicado_por") or conv.get("liberada_pela_equipe") or conv.get("lead_novo"))   # 14/12/2026: lead novo aceito pela triagem


def _pode_responder(contato: str) -> bool:
    """teste: só numeros_teste · producao: numeros_teste + leads que já receberam template da Celeste · aberto: todos.
    Override: Firestore config/atendimento {modo, numeros_teste}."""
    cfg = _cfg_atendimento()
    modo = cfg.get("modo", "teste")
    if modo == "aberto":
        return True
    if contato in {str(n) for n in (cfg.get("numeros_teste") or [])}:
        return True
    if modo == "producao":
        return _lead_contatado(contato)
    return False


# ----------------------------------------------------------------- histórico
def _ultimas_mensagens(ref, quantas: int = 15) -> list[dict]:
    """Últimas mensagens da conversa, em ordem cronológica, com `id` = wamid (para decidir se cabe resposta; ver silencio.py)."""
    docs = list(ref.collection("mensagens").order_by("recebido_em", direction=firestore.Query.DESCENDING).limit(quantas).stream())
    return [{**(d.to_dict() or {}), "id": d.id} for d in reversed(docs)]


def _nao_lidas(msgs: list[dict]) -> list[dict]:
    """Mensagens do lead que o modelo NÃO viu (13/11/2026, caso Mí).

    A ordem do histórico usa o horário de envio informado pela Meta (em segundos). Uma mensagem enviada enquanto a Celeste
    manda os balões fica antes deles na ordem, o histórico termina na Celeste e a mensagem ficava sem resposta para sempre.
    Aqui: mensagem do lead seguida de balões cuja resposta leu o histórico (`lido_em`) ANTES de ela chegar (`gravado_em`),
    sem nenhuma resposta posterior que a tenha lido."""
    fora = []
    for i, m in enumerate(msgs):
        if m.get("direcao") != "lead" or not m.get("gravado_em"):
            continue
        lidos = [x["lido_em"] for x in msgs[i + 1:] if x.get("direcao") != "lead" and x.get("lido_em")]
        if lidos and max(lidos) < m["gravado_em"]:
            fora.append(m)
    return fora


def _reposicionar_nao_lidas(ref) -> bool:
    """Põe as mensagens não lidas depois da resposta que não as viu (o horário original fica em `recebido_em_meta`)."""
    msgs = _ultimas_mensagens(ref, 20)
    fora = _nao_lidas(msgs)
    if not fora:
        return False
    base = max(m["recebido_em"] for m in msgs if m.get("recebido_em"))
    for k, m in enumerate(sorted(fora, key=lambda m: m["gravado_em"]), 1):
        ref.collection("mensagens").document(m["id"]).set({
            "recebido_em": base + timedelta(milliseconds=k), "recebido_em_meta": m.get("recebido_em"),
            "reposicionada_em": datetime.now(timezone.utc)}, merge=True)
    log.info("conversa %s: %d mensagem(ns) do lead chegaram durante o envio da resposta; reposicionadas e respondidas agora", ref.id, len(fora))
    return True


def _carimbar_lido_em(ref, lido_em: datetime) -> None:
    for m in _ultimas_mensagens(ref, 8):
        if m.get("direcao") == "celeste" and not m.get("lido_em") and m.get("recebido_em") and m["recebido_em"] >= lido_em:
            ref.collection("mensagens").document(m["id"]).set({"lido_em": lido_em}, merge=True)


def _historico(ref, mt: meta.Meta) -> tuple[list[dict], str | None]:
    """Converte as mensagens do Firestore em turnos user/assistant, agrupando balões consecutivos."""
    turnos: list[dict] = []
    ultimo_wamid = None
    textos: dict[str, str] = {}   # wamid → texto, para dizer ao modelo a qual mensagem o lead reagiu
    primeira_importada = None     # 07/12/2026: conversa que começou na recepção (mensagens importadas do MarketZap)
    for doc in ref.collection("mensagens").order_by("recebido_em").stream():
        m = doc.to_dict()
        if primeira_importada is None:
            primeira_importada = bool(m.get("importada"))
        textos[doc.id] = m.get("texto") or ""
        if m.get("direcao") == "lead":
            if m.get("tipo") == "reaction":
                # 13/11/2026: reação com emoji. Sem emoji (removida, ou gravada antes desta data) não entra no histórico
                emoji = (m.get("texto") or "").strip()
                if not emoji:
                    continue
                alvo = " ".join((textos.get(m.get("contexto_wamid") or "") or "").split())
                m = {**m, "tipo": "text", "texto": f'[o lead reagiu com {emoji} à sua mensagem "{alvo[:140]}"]' if alvo
                     else f"[o lead reagiu com {emoji} a uma mensagem sua]"}
            ultimo_wamid = doc.id
            blocos = _blocos_lead(doc, m, mt)
            if turnos and turnos[-1]["role"] == "user":
                turnos[-1]["content"].extend(blocos)
            else:
                turnos.append({"role": "user", "content": blocos})
        elif m.get("direcao") in ("celeste", "template", "humano"):
            texto = m.get("texto") or f"[template {m.get('template')}]"
            if m.get("direcao") == "humano" and m.get("autor") == "automática":
                texto = f"[mensagem automática do WhatsApp da clínica, não escrita por você]: {texto}"
            elif m.get("direcao") == "humano":
                texto = f"[mensagem enviada por uma pessoa da equipe, não por você]: {texto}"
            if turnos and turnos[-1]["role"] == "assistant":
                turnos[-1]["content"] += "\n---\n" + texto
            else:
                turnos.append({"role": "assistant", "content": texto})
    # a API exige que o 1º turno seja user; se a conversa começou com template, o modelo vê como assistant → prefixamos
    if turnos and turnos[0]["role"] == "assistant":
        turnos.insert(0, {"role": "user", "content": "[início da conversa — a primeira mensagem foi da clínica, antes de você assumir o atendimento]"
                          if primeira_importada else "[início da conversa — a Celeste enviou a primeira mensagem]"})
    # o motor injeta o contexto do lead no 1º turno se ele for string: compactamos blocos só-texto em string
    for t in turnos:
        if t["role"] == "user" and isinstance(t["content"], list) and all(b.get("type") == "text" for b in t["content"]):   # 27/10: o turno "[início…]" já é string
            t["content"] = "\n".join(b["text"] for b in t["content"])
    return turnos, ultimo_wamid


def _blocos_lead(doc, m: dict, mt: meta.Meta) -> list[dict]:
    tipo = m.get("tipo")
    if tipo == "text":
        return [{"type": "text", "text": m.get("texto") or ""}]
    if tipo in ("button", "interactive"):
        return [{"type": "text", "text": f"[clicou no botão: {m.get('botao') or m.get('texto')}]"}]
    if tipo in ("audio", "voice"):
        if m.get("transcricao") is None:
            transcr = ""
            try:
                conteudo, mime = mt.baixar_midia(m["media_id"])
                _guardar_midia(doc, conteudo, mime)
                transcr = transcricao.transcrever(conteudo, mime)
            except Exception as e:
                log.warning("áudio %s: %s", doc.id, e)
            doc.reference.set({"transcricao": transcr}, merge=True)
            m["transcricao"] = transcr
        return [{"type": "text", "text": f"[áudio do lead, transcrição: {m['transcricao']}]" if m["transcricao"]
                 else "[o lead mandou um áudio que não foi possível ouvir — peça com jeitinho para escrever]"}]
    if tipo == "image":
        try:
            conteudo, mime = mt.baixar_midia(m["media_id"])
            _guardar_midia(doc, conteudo, mime)
            legenda = f" Legenda: {m['texto']}" if m.get("texto") else ""
            return [{"type": "text", "text": f"[o lead enviou uma imagem.{legenda}]"},
                    {"type": "image", "source": {"type": "base64", "media_type": mime.split(";")[0] or "image/jpeg",
                                                 "data": base64.b64encode(conteudo).decode()}}]
        except Exception as e:
            log.warning("imagem %s: %s", doc.id, e)
            return [{"type": "text", "text": "[o lead enviou uma imagem que não pôde ser aberta]"}]
    return [{"type": "text", "text": f"[o lead enviou {tipo}{': ' + m['texto'] if m.get('texto') else ''}]"}]


def _guardar_midia(doc, conteudo: bytes, mime: str) -> None:
    if doc.to_dict().get("midia_gcs"):
        return
    try:
        ext = {"audio/ogg": "ogg", "image/jpeg": "jpg", "image/png": "png"}.get(mime.split(";")[0], "bin")
        caminho = f"{doc.reference.parent.parent.id}/{doc.id}.{ext}"
        storage.Client(project=config.PROJETO_GCP).bucket(BUCKET).blob(caminho).upload_from_string(conteudo, content_type=mime)
        doc.reference.set({"midia_gcs": f"gs://{BUCKET}/{caminho}"}, merge=True)
    except Exception as e:
        log.warning("não guardou mídia: %s", e)


# ----------------------------------------------------------------- ações laterais
MIDIA_SO_APOS_ENVIO = ("videos_enviados", "fotos_enviadas", "imagens_referencia_enviadas")   # 09/12/2026: a referência também (caso Heide: resposta descartada, imagem nunca saiu e ficou como enviada)


def _atualizar_conversa(ref, conv: dict, campos: dict) -> None:
    """Grava o que as ferramentas mudam. Vídeos e fotos ficam marcados só nesta resposta (em memória) e vão ao Firestore
    depois do envio real, em _midia: 28/10/2026, o lead pediu o vídeo e mandou outra mensagem; a resposta foi descartada,
    mas a seguinte já leu o vídeo como enviado e disse que ele estava "logo acima", sem nenhum dos dois o mandar."""
    conv.update(campos)
    gravar = {k: v for k, v in campos.items() if k not in MIDIA_SO_APOS_ENVIO}
    if gravar:
        ref.set(gravar, merge=True)


def _enviar_video(mt: meta.Meta, ref, conv: dict, chave: str) -> str:
    v = config.parametros()["videos"][chave]
    wamid = mt.enviar_video_link(destino(conv), v["url"])
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "video", "texto": f"[vídeo: {chave} — {v['descricao']}; quem aparece: {v.get('quem_aparece', 'a confirmar pela clínica')}]", "video": chave,
        "recebido_em": datetime.now(timezone.utc), "gravado_em": firestore.SERVER_TIMESTAMP})
    return wamid


def _enviar_foto(mt: meta.Meta, ref, conv: dict, grupo: str, slug: str, arquivo: str) -> int:
    """Uma foto de antes e depois (por doença ou por tratamento), com legenda. Devolve 1."""
    p = config.parametros()
    if grupo == "doenca":
        cfg, item = p["antes_e_depois"], p["antes_e_depois"]["doencas"][slug]
        legenda, rotulo, caminho = cfg["legenda"].format(doenca=item["nome"]), f"antes e depois: {item['nome']}", arquivo
    elif grupo == "referencia":   # 06/11/2026: imagem de referência composta (ilustração, não é paciente)
        cfg, item = p["imagens_referencia"], p["imagens_referencia"]["imagens"][slug]
        legenda, rotulo, caminho = item["legenda"], f"imagem de referência: {item['descricao']}", "imagens-referencia/" + arquivo
    else:
        cfg, item = p["antes_e_depois_tratamentos"], p["antes_e_depois_tratamentos"]["tratamentos"][slug]
        legenda, rotulo, caminho = cfg["legenda"].format(tratamento=item["nome"]), f"antes e depois do tratamento: {item['nome']}", "tratamentos/" + arquivo
    wamid = mt.enviar_imagem_link(destino(conv), cfg["base_url"] + arquivo, legenda)
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "image", "texto": f"[{rotulo} — {arquivo}] {legenda}", "imagem": caminho,
        "recebido_em": datetime.now(timezone.utc), "gravado_em": firestore.SERVER_TIMESTAMP})
    return 1


def _responder_abertura(ref, conv: dict, mt: meta.Meta, texto_lead: str) -> dict:
    """Dois balões fixos de apresentação, sem chamar o modelo (custo zero, resposta em segundos)."""
    nome_ia = config.parametros()["ia"].get("nome_atendente", "Celeste")
    baloes = abertura.baloes_abertura(nomes.nome_para_chamar(conv), texto_lead, nome_ia)
    enviados = 0
    for i, texto in enumerate(baloes):
        if i and SIMULAR_DELAY:
            time.sleep(1.2)
        wamid = mt.enviar_texto(destino(conv), texto)
        ref.collection("mensagens").document(wamid).set({
            "direcao": "celeste", "tipo": "text", "texto": texto, "modelo": "fixo-abertura",
            "recebido_em": datetime.now(timezone.utc), "gravado_em": firestore.SERVER_TIMESTAMP})
        enviados += 1
    campos = {"pendente_resposta": False, "ultima_msg_celeste_em": firestore.SERVER_TIMESTAMP, "total_msgs_celeste": firestore.Increment(enviados),
              "ultima": {"texto": baloes[-1][:160], "direcao": "celeste", "tipo": "text", "em": datetime.now(timezone.utc)}}
    if not conv.get("primeira_msg_celeste_em"):
        campos["primeira_msg_celeste_em"] = firestore.SERVER_TIMESTAMP
    ref.set(campos, merge=True)
    _espelhar_lead(conv)
    log.info("abertura fixa enviada sem modelo (conversa %s)", conv.get("id"))
    return {"ok": True, "enviado": enviados, "modelo": "fixo-abertura", "custo_usd": 0.0}


def _avisar_recepcao(mt: meta.Meta, conv: dict, motivo: str, resumo: str) -> None:
    rec = config.parametros()["ia"]["recepcao"]
    nome = conv.get("nome") or "lead sem nome"
    db.collection("encaminhamentos").document().set({
        "conversa_id": conv["id"], "contato": conv["contato"], "nome": nome, "frente": conv.get("frente"),
        "motivo": motivo, "resumo": resumo, "em": firestore.SERVER_TIMESTAMP, "atendido": False,
        "canal": getattr(mt, "nome", "meta")})
    if getattr(mt, "nome", "meta") == "mktzap":
        return   # 25/11/2026: o aviso é a própria passagem do atendimento para o setor da equipe, feita depois dos balões
    try:
        mt.enviar_template(rec["whatsapp"], rec["template_aviso"],
                           [nome, f"https://wa.me/{conv['contato']}", motivo.replace("_", " "), resumo[:300], conv.get("frente") or ""])
    except Exception as e:  # template ainda não aprovado → fica só no painel; tenta texto livre (só funciona com janela aberta)
        log.warning("aviso à recepção por template falhou (%s); tentando texto", e)
        try:
            mt.enviar_texto(rec["whatsapp"], f"Lead encaminhado pela Celeste\nNome: {nome}\nWhatsApp: https://wa.me/{conv['contato']}\n"
                                             f"Motivo: {motivo.replace('_', ' ')}\nResumo: {resumo}")
        except Exception as e2:
            log.error("aviso à recepção não entregue: %s", e2)


def _bloqueio_mktzap(ref, conv: dict, mt) -> dict | None:
    """Conversa do MarketZap: a Celeste só fala se o atendimento estiver aberto e no setor dela (25/11/2026).
    Devolve o resultado de 'não respondeu' ou None (pode responder; o atendimento atual fica gravado na conversa)."""
    if getattr(mt, "nome", "meta") != "mktzap":
        return None
    if canal.nunca_atender(conv.get("contato") or "") or canal.nunca_atender(conv.get("wa_id") or ""):   # 09/12/2026: equipe
        ref.set({"pendente_resposta": False, "modo": "humano", "aberta": False, "mktzap_bloqueio": "número da equipe (mktzap.nunca_atender)",
                 "mktzap_bloqueio_em": datetime.now(timezone.utc)}, merge=True)
        log.warning("conversa %s: número da equipe, a Celeste não fala nem mexe no atendimento", conv.get("id"))
        return {"ok": True, "ignorado": "MarketZap: número da equipe (mktzap.nunca_atender)"}
    so = {str(x) for x in (config.parametros().get("mktzap", {}).get("somente_numeros") or [])}
    if so and str(conv.get("contato") or "") not in so:   # 04/12/2026: MarketZap em teste: fora da lista, a Celeste não fala nem mexe no atendimento
        motivo = "número fora do teste do MarketZap (mktzap.somente_numeros)"
        ref.set({"pendente_resposta": False, "mktzap_bloqueio": motivo, "mktzap_bloqueio_em": datetime.now(timezone.utc)}, merge=True)
        log.warning("conversa %s sem resposta: %s", conv.get("id"), motivo)
        return {"ok": True, "ignorado": f"MarketZap: {motivo}"}
    falha_tecnica = False
    try:
        ok, motivo = mt.confirmar_atendimento(destino(conv))
    except Exception as e:   # noqa: BLE001  (MarketZap fora do ar: não responde agora; a mensagem fica pendente no histórico)
        ok, motivo = False, f"falha ao consultar o MarketZap: {str(e)[:160]}"
    if not ok and hasattr(mt, "trazer_para_celeste") and (conv.get("teste") or config.parametros().get("mktzap", {}).get("trazer_de_volta")):
        # 03/12/2026: número de teste que escreveu "do nada" ao número oficial cai no setor que o MarketZap escolher;
        # o atendimento vem para o setor da Celeste. 07/12/2026 (clínica): vale para todo lead da Celeste (lead dela fica com ela):
        # se o MarketZap fechou o atendimento e o lead voltou a escrever, o novo nasce no setor da recepção e ela traz de volta.
        # Conversa que a Celeste passou à equipe não chega aqui (fica fechada, em modo humano).
        base = motivo
        for tentativa in range(3):
            # 16/12/2026 (caso final 1910): o MarketZap devolveu HTTP 500 na troca de setor e o lead novo ficou 8 h sem resposta.
            # Erro do MarketZap: tenta de novo na hora (3 vezes) e, se não der, a conversa fica marcada para a rotina de jobs
            # (passagens.retentar_bloqueios) tentar de novo sozinha. Setor protegido (Médicos/Gerência) é regra, não erro: sem nova tentativa.
            try:
                if getattr(mt, "atendimento", None) is None and hasattr(mt, "localizar_atendimento"):
                    mt.localizar_atendimento(destino(conv), tentativas=3)   # o atendimento novo pode levar alguns segundos para aparecer
                ok = bool(mt.trazer_para_celeste())
                falha_tecnica = False
                break
            except Exception as e:   # noqa: BLE001
                motivo = f"{base}; falha ao trazer o atendimento para o setor da Celeste: {str(e)[:120]}"
                falha_tecnica = "protegido" not in str(e)
                if not falha_tecnica or tentativa == 2:
                    break
                time.sleep(3.0 * (tentativa + 1))
    if not ok:
        campos = {"pendente_resposta": False, "mktzap_bloqueio": motivo, "mktzap_bloqueio_em": datetime.now(timezone.utc),
                  "mktzap_retentar": falha_tecnica}
        if falha_tecnica:
            campos["mktzap_retentativas"] = firestore.Increment(1)
        ref.set(campos, merge=True)
        log.warning("conversa %s sem resposta: %s", conv.get("id"), motivo)
        return {"ok": True, "ignorado": f"MarketZap: {motivo}"}
    if conv.get("mktzap_retentar"):
        ref.set({"mktzap_retentar": False}, merge=True)
    if hasattr(mt, "assumir_responsavel"):
        try:   # 09/12/2026 (clínica): a Celeste aparece como Responsável do atendimento dela no MarketZap
            mt.assumir_responsavel()
        except Exception as e:   # noqa: BLE001  (não impede a resposta)
            log.warning("conversa %s: falha ao colocar a Celeste como responsável: %s", conv.get("id"), str(e)[:160])
    campos = mt.campos_conversa()
    conv.update(campos)
    ref.set(campos, merge=True)
    return None


def _passar_para_equipe_mktzap(ref, conv: dict, mt) -> None:
    """Lead encaminhado no MarketZap: atendimento vai para o setor de passagem (Comercial - resgate) e entra na distribuição."""
    agora = datetime.now(timezone.utc)
    try:
        r = mt.passar_para_equipe(destino(conv), conv.get("motivo_encaminhamento"))
    except Exception as e:   # noqa: BLE001
        log.error("passagem para a equipe no MarketZap falhou (conversa %s): %s", conv.get("id"), e)
        ref.set({"revisar": True, "revisar_motivo": f"passagem no MarketZap falhou: {str(e)[:160]}"}, merge=True)
        return
    ref.set({"mktzap_setor_id": r["setor"], "mktzap_passado_em": agora, "modo": "humano", "mktzap_passagem_conferida": r.get("conferido")}, merge=True)
    if r.get("conferido") is False:   # 14/12/2026: o MarketZap disse "sucesso", mas o atendimento não ficou no setor da equipe
        log.error("passagem da conversa %s NÃO ficou no setor %s depois de 3 tentativas", conv.get("id"), r["setor"])
        ref.set({"revisar": True, "revisar_motivo": f"o MarketZap não manteve o atendimento no setor {r['setor']} (conferido depois de encaminhar)"}, merge=True)
    ref.collection("mensagens").document(f"mktzap-passagem-{int(agora.timestamp())}").set({
        "direcao": "sistema", "tipo": "passagem", "texto": f"[atendimento {r['protocolo']} transferido para o setor {r['setor']} no MarketZap]",
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    log.info("conversa %s passada para a equipe no MarketZap (setor %s)", conv.get("id"), r["setor"])


def _status_fora_do_perfil() -> set[str]:
    f = (config.parametros().get("mktzap") or {}).get("finalizar_fora_do_perfil") or {}
    return set(f.get("status") or []) if f.get("ativo") else set()


def _finalizar_no_mktzap(ref, conv: dict, mt, chave: str = "finalizar_opt_out", motivo: str = "lead não quer") -> bool:
    """08/12/2026 (clínica): lead disse que não quer → o atendimento é finalizado no MarketZap com o motivo de `mktzap.finalizar_opt_out`
    ("Insucesso"), para a caixinha não ficar aberta no setor da Celeste. Só depois da despedida enviada. Falha aqui não derruba a
    resposta: fica anotada na conversa. Desligado enquanto não houver `ativo`, `status_id` e `usuario_id` (quem assina o fechamento).
    10/12/2026: `chave` = `finalizar_ja_agendada` para quem disse que a consulta já está marcada (motivo próprio no MarketZap)."""
    mz = config.parametros().get("mktzap") or {}
    f = dict(mz.get(chave) or {})
    if chave != "finalizar_opt_out" and not f.get("usuario_id"):
        f["usuario_id"] = (mz.get("finalizar_opt_out") or {}).get("usuario_id") or mz.get("usuario_celeste_id")
    if getattr(mt, "nome", "meta") != "mktzap" or not hasattr(mt, "finalizar"):
        return False
    if not f.get("ativo") or not f.get("status_id") or not f.get("usuario_id"):
        return False
    agora = datetime.now(timezone.utc)
    try:
        r = mt.finalizar(destino(conv), int(f["status_id"]), int(f["usuario_id"]))
    except Exception as e:   # noqa: BLE001
        log.warning("atendimento não finalizado no MarketZap (conversa %s): %s", conv.get("id"), e)
        ref.set({"mktzap_finalizar_erro": str(e)[:160], "mktzap_finalizar_erro_em": agora}, merge=True)
        return False
    ref.set({"mktzap_finalizado_em": agora, "mktzap_finalizado_status_id": r["status_id"]}, merge=True)
    ref.collection("mensagens").document(f"mktzap-finalizado-{int(agora.timestamp())}").set({
        "direcao": "sistema", "tipo": "finalizacao", "texto": f"[atendimento {r['protocolo']} finalizado no MarketZap: {motivo}]",
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    log.info("conversa %s: atendimento %s finalizado no MarketZap (%s)", conv.get("id"), r["protocolo"], motivo)
    return True


def destino(conv: dict) -> str:
    """Número para onde a Celeste responde: o que a Meta usa (`wa_id`, sem o 9 em alguns DDDs) ou o da base (03/11/2026)."""
    return conv.get("wa_id") or conv["contato"]


def _marcar_em_conversa_se_respondeu_template(ref, conv: dict) -> bool:
    """03/11/2026 (decisão da clínica, caso Felipe): o lead respondeu a um template ("Sim, tenho interesse", texto livre) → a conversa
    sai de "Template enviado (n°)" para "Em conversa" antes da resposta. Os desfechos continuam sendo registrados pela Celeste."""
    if not str(conv.get("status") or "").startswith("Template enviado"):
        return False
    campos = {"status": "Em conversa", "respondeu_template_em": datetime.now(timezone.utc)}
    conv.update(campos)
    ref.set(campos, merge=True)
    _espelhar_lead(conv)
    return True


def _responder_cortesia_apos_opt_out(ref, conv: dict, mt: meta.Meta, texto_lead: str) -> dict:
    """Lead que saiu (opt-out) e logo depois só agradeceu ou fechou: uma linha fixa, sem modelo; a conversa volta a ficar fechada."""
    b = config.parametros()["t1_botoes"]
    nome = primeiro_nome_conversa(conv)
    modelo = b["cortesia_agradecimento_texto"] if abertura.e_agradecimento_solto(texto_lead) else b["cortesia_fechamento_texto"]
    texto = modelo.replace("{nome}", nome).replace(", !", "!").replace(" , ", " ")
    wamid = mt.enviar_texto(destino(conv), texto)
    agora = datetime.now(timezone.utc)
    ref.collection("mensagens").document(wamid).set({
        "direcao": "celeste", "tipo": "text", "texto": texto, "modelo": "fixo-cortesia",
        "recebido_em": agora, "gravado_em": firestore.SERVER_TIMESTAMP})
    campos = {"aberta": False, "pendente_resposta": False, "ultima_msg_celeste_em": firestore.SERVER_TIMESTAMP,
              "ultima": {"texto": texto[:160], "direcao": "celeste", "tipo": "text", "em": agora}}
    conv.update(campos); ref.set(campos, merge=True)
    _finalizar_no_mktzap(ref, conv, mt)   # o lead escreveu de novo depois de sair: o atendimento reaberto também é fechado
    return {"ok": True, "enviado": 1, "fluxo": "cortesia_apos_opt_out"}


def _cancelar_retorno_se_lead_voltou(ref, conv: dict) -> bool:
    """O lead pediu 'me chama na terça' e voltou a falar antes: o retorno combinado deixa de fazer sentido (02/11/2026, incidente Juninho:
    o status ficou parado em 'Vamos retornar…' enquanto a conversa seguia, e o lead continuou na fila do job de retornos).
    Status volta a 'Em conversa' e `proximo_recontato_em` é apagado na conversa e no lead; se ele pedir de novo, a Celeste regrava."""
    if conv.get("status") != "Vamos retornar na data solicitada":
        return False
    campos = {"status": "Em conversa", "proximo_recontato_em": None, "retorno_cancelado_em": datetime.now(timezone.utc)}
    conv.update(campos)
    ref.set(campos, merge=True)
    _espelhar_lead(conv)
    log.info("retorno combinado cancelado: o lead voltou a falar (conversa %s)", conv.get("id"))
    return True


def _espelhar_lead(conv: dict) -> None:
    """Mantém `leads/{celular}` (fila de disparos) coerente com a conversa: status, opt-out, datas de recontato."""
    campos = {"status_ia": conv.get("status"), "ultima_msg_lead_em": datetime.now(timezone.utc), "conversa_id": conv["id"]}
    if conv.get("opt_out"):
        campos["opt_out"] = True
    if conv.get("nome_tratamento"):   # 13/11/2026: o nome que o lead disse vale também nos próximos templates da esteira
        campos["nome_tratamento"] = conv["nome_tratamento"]
    if "proximo_recontato_em" in conv:
        campos["proximo_recontato_em"] = conv["proximo_recontato_em"]
    if conv.get("status") == "Agendado":
        campos["elegivel"] = False
    ref = db.collection("leads").document(conv["contato"])
    if ref.get().exists:
        ref.set(campos, merge=True)
    elif conv.get("teste") or _e_numero_teste(conv.get("contato", "")):
        # 27/10/2026: número de teste da clínica entra na fila como lead já contatado (passo 1), para o retorno combinado
        # e os demais recontatos poderem ser testados de verdade. `teste: true` o mantém fora da Gestão/Funil e da carga das 6h.
        nome = (conv.get("nome") or "").strip()
        agora = datetime.now(timezone.utc)
        ref.set({"celular": conv["contato"], "nome": nome, "primeiro_nome": nomes.primeiro_nome_real(nome), "frente": "leads_perdidos",
                 "origem": "teste", "teste": True, "elegivel": True, "opt_out": False, "na_janela": False, "passo": 1, "ciclos": 1, "ciclo": 1,
                 "lead_created_at": agora, "carregado_em": agora, "disponibilizado_em": agora, **campos}, merge=True)


# ----------------------------------------------------------------- custo e métricas
def _registrar_chamada(conversa_id: str, res: motor.Resultado, segundos: float) -> None:
    hoje = datetime.now(FUSO).strftime("%Y-%m-%d")
    db.collection("chamadas_ia").document().set({
        "conversa_id": conversa_id, "modelo": res.modelo, "custo_usd": res.custo_usd, "tokens": res.tokens,
        "chamadas": res.chamadas, "ferramentas": res.ferramentas, "baloes": len(res.baloes), "refusal": res.refusal,
        "latencia_s": round(segundos, 2), "dia": hoje, "em": firestore.SERVER_TIMESTAMP})
    db.collection("custos_diarios").document(hoje).set(
        {"custo_usd": firestore.Increment(res.custo_usd), "chamadas": firestore.Increment(res.chamadas)}, merge=True)


def _custo_hoje() -> float:
    d = db.collection("custos_diarios").document(datetime.now(FUSO).strftime("%Y-%m-%d")).get().to_dict() or {}
    return float(d.get("custo_usd", 0))


def _horario_comercial() -> bool:
    agora = datetime.now(FUSO)
    return agora.weekday() < 5 and 9 <= agora.hour < 19
