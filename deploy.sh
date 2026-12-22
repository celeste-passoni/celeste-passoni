#!/usr/bin/env bash
# Publica a Celeste no Cloud Run.  Uso: ./deploy.sh [gateway|orquestrador|painel|jobs|todos]
# Pré-requisitos: gcloud autenticado no projeto; segredos criados no Secret Manager.
set -euo pipefail
PROJETO="vertical-theory-489419-a7"; REGIAO="southamerica-east1"
ALVO="${1:-todos}"
# IMAGEM_PRONTA=<tag completa> pula o build e só publica (útil quando o build já existe)
if [ -n "${IMAGEM_PRONTA:-}" ]; then
  IMAGEM="$IMAGEM_PRONTA"; echo ">> usando imagem pronta ${IMAGEM}"
else
  IMAGEM="${REGIAO}-docker.pkg.dev/${PROJETO}/celeste/celeste:$(date +%Y%m%d-%H%M%S)"
  echo ">> construindo imagem ${IMAGEM}"
  # a conta de implantação não tem viewer do projeto para transmitir o log: submete assíncrono e consulta o status
  BUILD_ID=$(gcloud builds submit --project "$PROJETO" --region "$REGIAO" --tag "$IMAGEM" --async --quiet --format='value(id)' . 2>/dev/null | tail -1)
  echo ">> build ${BUILD_ID}"
  while :; do
    STATUS=$(gcloud builds describe "$BUILD_ID" --project "$PROJETO" --region "$REGIAO" --format='value(status)')
    case "$STATUS" in
      SUCCESS) echo ">> build concluído"; break ;;
      FAILURE|CANCELLED|TIMEOUT|EXPIRED|INTERNAL_ERROR) echo "build falhou: $STATUS"; exit 1 ;;
      *) sleep 15 ;;
    esac
  done
fi

deploy_orq() {
  gcloud run deploy celeste-orquestrador --project "$PROJETO" --region "$REGIAO" --image "$IMAGEM" \
    --service-account "celeste-orquestrador@${PROJETO}.iam.gserviceaccount.com" \
    --no-allow-unauthenticated --timeout 600 --concurrency 4 --memory 1Gi --cpu 1 --min-instances 0 --max-instances 5 \
    --set-env-vars "SERVICO=orquestrador,GCP_PROJECT=${PROJETO},GCP_REGION=${REGIAO}" --quiet
  # o gateway (via Cloud Tasks, token OIDC) pode invocar o orquestrador
  gcloud run services add-iam-policy-binding celeste-orquestrador --project "$PROJETO" --region "$REGIAO" \
    --member "serviceAccount:celeste-gateway@${PROJETO}.iam.gserviceaccount.com" --role roles/run.invoker --quiet
  # regrava o cache do prompt logo após publicar (14/10/2026): senão a 1ª mensagem de lead paga a gravação (~30 s a mais)
  gcloud scheduler jobs run celeste-aquecer-cache --project "$PROJETO" --location "$REGIAO" --quiet >/dev/null 2>&1 \
    && echo ">> cache do prompt: regravação disparada" || echo ">> cache do prompt: não foi possível disparar (agendador celeste-aquecer-cache)"
}

deploy_gw() {
  URL_ORQ=$(gcloud run services describe celeste-orquestrador --project "$PROJETO" --region "$REGIAO" --format 'value(status.url)')
  gcloud run deploy celeste-gateway --project "$PROJETO" --region "$REGIAO" --image "$IMAGEM" \
    --service-account "celeste-gateway@${PROJETO}.iam.gserviceaccount.com" \
    --allow-unauthenticated --timeout 60 --concurrency 40 --memory 512Mi --cpu 1 --min-instances 1 --max-instances 5 \
    --set-env-vars "SERVICO=gateway,GCP_PROJECT=${PROJETO},GCP_REGION=${REGIAO},URL_ORQUESTRADOR=${URL_ORQ},FILA_TASKS=celeste-debounce" --quiet
  echo ">> webhook da Meta: $(gcloud run services describe celeste-gateway --project "$PROJETO" --region "$REGIAO" --format 'value(status.url)')/webhook"
}

deploy_painel() {
  gcloud run deploy celeste-painel --project "$PROJETO" --region "$REGIAO" --image "$IMAGEM"     --service-account "celeste-painel@${PROJETO}.iam.gserviceaccount.com"     --allow-unauthenticated --timeout 60 --memory 512Mi --cpu 1 --min-instances 0 --max-instances 2     --set-env-vars "SERVICO=painel,GCP_PROJECT=${PROJETO},GCP_REGION=${REGIAO},URL_ORQUESTRADOR=$(gcloud run services describe celeste-orquestrador --project "$PROJETO" --region "$REGIAO" --format 'value(status.url)'),URL_JOBS=$(gcloud run services describe celeste-jobs --project "$PROJETO" --region "$REGIAO" --format 'value(status.url)')" --quiet
  gcloud run services add-iam-policy-binding celeste-orquestrador --project "$PROJETO" --region "$REGIAO" \
    --member "serviceAccount:celeste-painel@${PROJETO}.iam.gserviceaccount.com" --role roles/run.invoker --quiet
  gcloud run services add-iam-policy-binding celeste-jobs --project "$PROJETO" --region "$REGIAO" \
    --member "serviceAccount:celeste-painel@${PROJETO}.iam.gserviceaccount.com" --role roles/run.invoker --quiet
  echo ">> painel: $(gcloud run services describe celeste-painel --project "$PROJETO" --region "$REGIAO" --format 'value(status.url)')  (usuário passoni; senha no segredo painel-senha)"
}

deploy_jobs() {
  gcloud run deploy celeste-jobs --project "$PROJETO" --region "$REGIAO" --image "$IMAGEM"     --service-account "celeste-jobs@${PROJETO}.iam.gserviceaccount.com"     --no-allow-unauthenticated --timeout 1800 --concurrency 1 --memory 1Gi --cpu 1 --min-instances 0 --max-instances 3     --set-env-vars "SERVICO=jobs,GCP_PROJECT=${PROJETO},GCP_REGION=${REGIAO},URL_ORQUESTRADOR=$(gcloud run services describe celeste-orquestrador --project "$PROJETO" --region "$REGIAO" --format 'value(status.url)')" --quiet
  gcloud run services add-iam-policy-binding celeste-orquestrador --project "$PROJETO" --region "$REGIAO" \
    --member "serviceAccount:celeste-jobs@${PROJETO}.iam.gserviceaccount.com" --role roles/run.invoker --quiet
  URL=$(gcloud run services describe celeste-jobs --project "$PROJETO" --region "$REGIAO" --format 'value(status.url)')
  SA="celeste-jobs@${PROJETO}.iam.gserviceaccount.com"
  gcloud run services add-iam-policy-binding celeste-jobs --project "$PROJETO" --region "$REGIAO" --member "serviceAccount:$SA" --role roles/run.invoker --quiet
  agendar() {  # nome cron caminho — nunca religa um agendador: novo nasce pausado, pausado continua pausado (incidente de 13–14/10/2026)
    ESTADO=$(gcloud scheduler jobs describe "$1" --project "$PROJETO" --location "$REGIAO" --format 'value(state)' 2>/dev/null || true)
    if [ -n "$ESTADO" ]; then ACAO=update; else ACAO=create; fi
    gcloud scheduler jobs $ACAO http "$1" --project "$PROJETO" --location "$REGIAO" --schedule "$2" --time-zone "America/Sao_Paulo"       --uri "${URL}$3" --http-method POST --oidc-service-account-email "$SA" --attempt-deadline 1800s --quiet
    if [ "$ESTADO" != "ENABLED" ]; then
      gcloud scheduler jobs pause "$1" --project "$PROJETO" --location "$REGIAO" --quiet >/dev/null 2>&1 || true
      echo ">> agendador $1: $( [ -z "$ESTADO" ] && echo 'criado PAUSADO' || echo 'mantido PAUSADO' )"
    fi
  }
  agendar celeste-carregar-base "0 6 * * *"        /jobs/carregar-base
  agendar celeste-disparos      "*/10 10-15,19-21 * * *"  /jobs/disparos   # 17/12/2026 (clínica): manhã a partir das 10h. 16/12/2026 (clínica): manhã até as 16h (disparos.rodada_duracao_por_inicio). 10/12/2026 (clínica): noite às 19h30 (o job recusa 19h00–19h20, fora de disparos.rodadas). 07/12/2026 (clínica): rodadas das 11h e das 20h, todos os dias (disparos.rodadas); a cada 10 min dentro da rodada para dar conta do volume e tentar de novo quem estava em conversa ao vivo. Antes: de hora em hora, 9h–18h
  agendar celeste-espelho       "0,46,50 0 * * *"   /jobs/espelho        # 22/12/2026 (Tecnologia): mais uma rodada às 00:50, de garantia caso as tabelas da clínica passem de 00:46 (termina ~00:58). 22/12/2026 (Tecnologia): as tabelas da clínica terminam ~00:45 e o Power BI atualiza à 1h; a 2ª rodada passou de 00:50 para 00:46 (leva ~8 min, termina ~00:54). Antes: 21/12/2026 (Tecnologia): o Power BI atualiza à 1h e pegava o funil da véspera (o espelho rodava 01:20 e terminava 01:28). Agora 00:00 (fecha o dia da Celeste: chamados, entregues, respostas) e 00:50 (com as bases da clínica, prontas ~00:49; termina ~00:58). Antes: 18/12/2026 (Tecnologia): bases da clínica passam a atualizar à meia-noite (TI Clinic 00:02, MktZap 00:05); 01:20 depois do Dataform da 01:00 e 04:20 depois do das 04:10. Antes: 11/11/2026 (clínica): 21h, para o BI ter o dia ainda à noite; a rodada da meia-noite (era 00:30) fecha o dia anterior completo para o funil_templates D-1
  agendar celeste-espelho-4h    "20 4 * * *"        /jobs/espelho        # 21/12/2026: a rodada das 04:20 (depois do Dataform das 04:10) ganhou agendador próprio; criado LIGADO direto no Cloud Scheduler
  agendar celeste-lembretes     "0 9-19 * * *"    /jobs/lembretes      # retomada no mesmo dia, todos os dias (06/11/2026); ligado pela clínica em 06/11/2026
  agendar celeste-rotinas-consulta "0 7-19 * * *"  /jobs/rotinas-consulta   # lembretes da consulta agendada (C48/C24/CHOJ); nasce PAUSADO
  agendar celeste-retornos      "*/5 * * * *"     /jobs/retornos         # retorno combinado, qualquer dia/hora; a cada 5 min (02/11/2026, antes todo minuto); LIGADO em 02/11
  agendar celeste-agendamentos-bi "0 2,6 * * *" /jobs/agendamentos-bi   # 18/12/2026 (Tecnologia): às 2h e às 6h com o dia anterior (bases à meia-noite). Antes: 17/12/2026 (Tecnologia): resumo Agendamentos pela regra do BI, 20h30
  agendar celeste-fechamento "50 7 * * *" /jobs/fechamento-celeste   # 17/12/2026 (Tecnologia): fechamento da Celeste só às 7h50 (dia anterior); a parcial das 20h50 foi desligada a pedido dele (o resumo das 20h30 substitui)
  agendar celeste-fechamento-parcial "0 22 * * *" /jobs/fechamento-celeste   # 18/12/2026 (Tecnologia): parcial do dia às 22h (mesma mensagem do fechamento, ao vivo; depois do meio-dia o job manda a parcial)
  agendar celeste-relatorio-agendamentos "0 0,10-23 * * *" /jobs/relatorio-agendamentos   # 11/12/2026 (Tecnologia): consultas marcadas por "marcado por", de hora em hora das 10h às 00h
  agendar celeste-aquecer-cache "0,50 * * * *"     /jobs/aquecer-cache   # 24 h (01/11/2026): parar à noite fazia o cache morrer e ser regravado às 6h (US$ 0,91 > 7 pings)
  # mantém o orquestrador acordado (GET /status, sem custo de modelo): sem isso a instância desliga após ~15 min ocioso
  # e a 1ª resposta da conversa paga a inicialização (14/10/2026: 4 religadas em 3 h de teste)
  ORQ="$(gcloud run services describe celeste-orquestrador --project "$PROJETO" --region "$REGIAO" --format 'value(status.url)')"
  ESTADO=$(gcloud scheduler jobs describe celeste-manter-quente --project "$PROJETO" --location "$REGIAO" --format 'value(state)' 2>/dev/null || true)
  if [ -n "$ESTADO" ]; then ACAO=update; else ACAO=create; fi
  gcloud scheduler jobs $ACAO http celeste-manter-quente --project "$PROJETO" --location "$REGIAO" --schedule "*/10 6-23 * * *" --time-zone "America/Sao_Paulo" \
    --uri "${ORQ}/status" --http-method GET --oidc-service-account-email "$SA" --attempt-deadline 60s --quiet
  if [ -n "$ESTADO" ] && [ "$ESTADO" != "ENABLED" ]; then gcloud scheduler jobs pause celeste-manter-quente --project "$PROJETO" --location "$REGIAO" --quiet >/dev/null 2>&1 || true; fi
}

case "$ALVO" in
  painel) deploy_painel ;;
  jobs) deploy_jobs ;;
  orquestrador) deploy_orq ;;
  gateway) deploy_gw ;;
  todos) deploy_orq; deploy_gw; deploy_painel; deploy_jobs ;;
  *) echo "alvo inválido: $ALVO"; exit 1 ;;
esac
