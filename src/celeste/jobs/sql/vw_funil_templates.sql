-- vw_funil_templates (05/11/2026, pedido da clínica): eficiência da esteira da Celeste POR ETAPA (T1→T4) E POR VERSÃO DE TEMPLATE.
-- Grão: 1 linha por lead × envio de template, mais 1 linha por lead disponibilizado/aguardando uma etapa que ainda não recebeu.
-- No Power BI, toda métrica é CONTAGEM DISTINTA de `contato` com o filtro da coluna (ex.: chamado = TRUE). A coluna "Total"
-- é a mesma contagem sem filtrar etapa (lead distinto, não soma das etapas).
-- Regras iguais às do funil de resgate (frente 'Perdidos IA'): disponibilizados de automacoes.leads_disponibilizados_diario;
-- marcação/consulta/comparecimento de gold.atendimentos com marcadopor = Celeste Maria a partir de 28/10/2026 (sem 'PC - AVALIAÇÃO');
-- venda de silver.vendas tipo RESGATE com marcadopor = Celeste Maria; números de teste fora (ia_atendimento.numeros_teste + conversas de teste).
-- Atribuição: resposta vai para o template que o lead respondeu (contexto do WhatsApp) ou, sem contexto, ao último template
-- recebido antes dela; marcação (e o que vem dela: consulta, comparecimento, venda) vai para o último template recebido antes
-- da marcação. Cada lead marcado conta em UMA etapa só.
-- 08/12/2026 (clínica): o funil mostra o DIA DE HOJE também, até a hora em que o espelho rodou (antes, D-1 desde 06/11: só até ontem) (envios, respostas, marcações, vendas, disponibilizações);
-- o espelho roda às 00:30 para a tabela da manhã ter o dia anterior completo. status_lead e status de entrega são os atuais.
-- status_lead (06/11/2026): o mesmo status do painel da Celeste (leads.status_ia; opt-out → 'Não quer (opt-out)'), com
-- 'Em conversa' dividido em 'Em conversa - Interagiu' quando o lead escreveu texto livre (não só clicou em botão).
-- texto_livre (13/11/2026, pedido da clínica; 09/12: inclui quem clicou no botão e depois escreveu): o lead que escreveu conta UMA vez, no último template da
-- esteira (etapa T1, T2 ou T3) enviado antes da primeira resposta escrita dele. Retomada, recontato e retorno combinado não
-- recebem o texto livre (vai para o template da esteira anterior), para o total da tabela T1–T3 bater com o gráfico de status.
-- tipo_resposta continua sendo a resposta a cada envio.
-- Linhas 'Base' (02/12/2026, pedido da clínica): 1 linha por lead × mês em que ele esteve na base de 90 a 120 dias da Celeste
-- (automacoes.resgate_leads_diario, frente 'Perdidos IA', D-1), com etapa 'Base', etapa_ordem 99 (fora da matriz T1–T3) e a
-- coluna data_na_base (1º dia do lead na base naquele mês). "Leads disponibilizados no mês" = quem esteve na base no mês ou
-- recebeu template no mês. Todas as flags do funil são FALSE nessas linhas.
-- 12/12/2026 (clínica: "a contagem tem que ser por consultas e não leads"): cada agendamento da Celeste no TI Saúde conta.
-- A 1ª consulta do contato continua na linha de sempre (a do template que levou a ela, ou 'Sem template'). Cada consulta A MAIS
-- no mesmo WhatsApp (ex.: a lead marcou também para a mãe) vira uma linha extra, cópia da linha principal do lead com
-- codigo_fluxo = 'Consulta adicional', marcou = TRUE e os dados daquela consulta; chamado, disponibilizado, entregue, respondeu,
-- texto_livre e venda ficam FALSE/0 nela, e o contato e as datas de envio/disponibilização são os da linha principal, para
-- NENHUMA contagem distinta de leads mudar. No Power BI, marcados/agendados/decorridas/comparecimentos = CONTAGEM DE LINHAS
-- com a coluna TRUE (não mais contagem distinta de contato).
-- Dia de marcação (mesma data): o TI Saúde troca a data de marcação quando o agendamento é editado (remarcação, confirmação).
-- Como os ids seguem a ordem de criação, o dia original é a menor data de marcação entre o agendamento e os de id maior
-- (orig_tisaude). Vale para o que a base mostra como marcado de 01/12/2026 em diante; outubro e novembro ficam como publicados.
-- Gerada pelo espelho noturno (celeste.jobs.espelho); a fonte é este arquivo no repositório.
WITH
-- 18/12/2026 (clínica: "os dados têm que estar atualizados no mesmo horário da base do TI Saúde, para os agendamentos baterem"):
-- TODO o funil (envios, respostas, lead novo, disponibilizações, opt-out, vendas) vai só até a última carga da gold.atendimentos
-- (MAX(data_atualizacao), o "Atualizado em" do Power BI). Antes: até a hora em que o espelho rodou.
corte AS (
  SELECT TIMESTAMP(MAX(data_atualizacao), 'America/Sao_Paulo') AS em FROM `vertical-theory-489419-a7.gold.atendimentos`
),
etapas AS (
  SELECT * FROM UNNEST([
    STRUCT('T1' AS codigo, 1 AS ordem, CAST(NULL AS STRING) AS anterior, 0 AS prazo_dias),
    STRUCT('T2', 2, 'T1', 1),
    STRUCT('T3', 3, CAST(NULL AS STRING), 0),   -- 06/11/2026: T3 fora da esteira (ninguém fica 'aguardando' T3)
    STRUCT('T4', 4, 'T2', 3)])                  -- encerramento 3 dias depois do T2 (conta na coluna T3 pelo de-para)
),
teste AS (
  SELECT contato FROM `vertical-theory-489419-a7.ia_atendimento.numeros_teste`
  UNION DISTINCT
  SELECT CAST(contato AS STRING) FROM `vertical-theory-489419-a7.ia_atendimento.conversas` WHERE teste
  UNION DISTINCT
  SELECT CAST(celular AS STRING) FROM `vertical-theory-489419-a7.ia_atendimento.leads` WHERE teste
),
disp AS (   -- base da Celeste no funil da clínica
  SELECT contato, MIN(data_disponibilizacao) AS data_disponibilizacao
  FROM `vertical-theory-489419-a7.automacoes.leads_disponibilizados_diario`
  WHERE frente = 'Perdidos IA' AND data_disponibilizacao <= DATE((SELECT em FROM corte), 'America/Sao_Paulo')   -- até hoje (08/12/2026)
  GROUP BY contato
),
base_mes AS (   -- 02/12/2026: leads na base diária da Celeste, por mês (D-1)
  SELECT CAST(contato AS STRING) AS contato, DATE_TRUNC(data_execucao, MONTH) AS mes, MIN(data_execucao) AS data_na_base
  FROM `vertical-theory-489419-a7.automacoes.resgate_leads_diario`
  WHERE frente = 'Perdidos IA' AND data_execucao <= DATE((SELECT em FROM corte), 'America/Sao_Paulo')   -- até hoje (08/12/2026)
    AND CAST(contato AS STRING) NOT IN (SELECT contato FROM teste)
  GROUP BY 1, 2
),
optout AS (
  SELECT CAST(celular AS STRING) AS contato FROM `vertical-theory-489419-a7.ia_atendimento.leads` WHERE opt_out
  UNION DISTINCT
  SELECT CAST(contato AS STRING) FROM `vertical-theory-489419-a7.ia_atendimento.conversas` WHERE opt_out AND (opt_out_em IS NULL OR opt_out_em <= (SELECT em FROM corte))
),
envios AS (
  SELECT
    CAST(l.celular AS STRING) AS contato,
    JSON_VALUE(x, '$.codigo') AS codigo,
    JSON_VALUE(x, '$.template') AS template,
    TIMESTAMP(JSON_VALUE(x, '$.em')) AS enviado_em,
    JSON_VALUE(x, '$.wamid') AS wamid,
    JSON_VALUE(x, '$.motivo') AS motivo_envio
  FROM `vertical-theory-489419-a7.ia_atendimento.leads` l, UNNEST(JSON_QUERY_ARRAY(l.templates_enviados)) x
  WHERE JSON_VALUE(x, '$.codigo') IS NOT NULL
    AND CAST(l.celular AS STRING) NOT IN (SELECT contato FROM teste)
    AND TIMESTAMP(JSON_VALUE(x, '$.em')) <= (SELECT em FROM corte)   -- até agora (08/12/2026)
),
envios_ord AS (
  SELECT e.*,
    LEAD(e.enviado_em) OVER (PARTITION BY e.contato ORDER BY e.enviado_em) AS proximo_envio_em,
    ROW_NUMBER() OVER (PARTITION BY e.contato, e.codigo ORDER BY e.enviado_em) AS envio_na_etapa
  FROM envios e
),
msgs_lead AS (
  SELECT m._id AS msg_id, CAST(c.contato AS STRING) AS contato, m.recebido_em, m.botao, m.contexto_wamid, m.tipo
  FROM `vertical-theory-489419-a7.ia_atendimento.mensagens` m
  JOIN `vertical-theory-489419-a7.ia_atendimento.conversas` c ON c._id = m._pai_id
  WHERE m.direcao = 'lead' AND m.recebido_em IS NOT NULL AND m.recebido_em <= (SELECT em FROM corte)   -- até agora (08/12/2026)
    AND NOT COALESCE(m.importada, FALSE)   -- 09/12/2026: conversa da recepção copiada para a Celeste (passagem) não é resposta a ela
),
escrita_pos_template AS (   -- 09/12/2026: mensagem escrita (não botão) DEPOIS do 1º template da Celeste ao lead
  SELECT ml.contato, ml.recebido_em
  FROM msgs_lead ml
  JOIN (SELECT contato, MIN(enviado_em) AS primeiro_envio FROM envios GROUP BY contato) pe ON pe.contato = ml.contato
  WHERE ml.botao IS NULL AND ml.tipo IN ('text', 'audio', 'image', 'document') AND ml.recebido_em >= pe.primeiro_envio
),
resp_janela AS (   -- sem contexto: último template recebido antes da mensagem
  SELECT ml.msg_id, e.wamid
  FROM msgs_lead ml
  JOIN envios_ord e ON e.contato = ml.contato AND ml.recebido_em >= e.enviado_em
  QUALIFY ROW_NUMBER() OVER (PARTITION BY ml.msg_id ORDER BY e.enviado_em DESC) = 1
),
resp AS (
  SELECT ml.msg_id, ml.recebido_em, ml.botao, COALESCE(ctx.wamid, rj.wamid) AS wamid
  FROM msgs_lead ml
  LEFT JOIN envios_ord ctx ON ctx.wamid = ml.contexto_wamid
  LEFT JOIN resp_janela rj ON rj.msg_id = ml.msg_id
),
primeira_resp AS (
  SELECT wamid,
    MIN(recebido_em) AS primeira_resposta_em,
    ARRAY_AGG(STRUCT(botao) ORDER BY recebido_em LIMIT 1)[OFFSET(0)].botao AS primeiro_botao,
    COUNT(*) AS mensagens_do_lead
  FROM resp WHERE wamid IS NOT NULL
  GROUP BY wamid
),
agend_celeste AS (   -- 09/12/2026: agendamentos que a própria Celeste registrou (número do agendamento no TI Saúde)
  -- 12/12/2026 (clínica): + as consultas das OUTRAS pessoas marcadas na mesma conversa (a amiga, o marido), em agendamentos_adicionais.
  -- O contato é sempre o da CONVERSA (o lead), mesmo que o cadastro da outra pessoa tenha o celular dela: é mais uma consulta do lead.
  SELECT * FROM (
    SELECT id_agendamento_tisaude AS id_agendamento, CAST(contato AS STRING) AS contato, agendado_em,
      SAFE.PARSE_DATE('%Y-%m-%d', JSON_VALUE(agendamento, '$.data')) AS data_consulta
    FROM `vertical-theory-489419-a7.ia_atendimento.conversas`
    WHERE id_agendamento_tisaude IS NOT NULL AND agendado_em IS NOT NULL AND NOT COALESCE(teste, FALSE)
    UNION ALL
    SELECT SAFE_CAST(JSON_VALUE(x, '$.id') AS INT64), CAST(c.contato AS STRING), SAFE_CAST(JSON_VALUE(x, '$.agendado_em') AS TIMESTAMP),
      SAFE.PARSE_DATE('%Y-%m-%d', JSON_VALUE(x, '$.data'))
    FROM `vertical-theory-489419-a7.ia_atendimento.conversas` c, UNNEST(JSON_EXTRACT_ARRAY(c.agendamentos_adicionais)) x
    WHERE NOT COALESCE(c.teste, FALSE) AND SAFE_CAST(JSON_VALUE(x, '$.id') AS INT64) IS NOT NULL
  )
  WHERE agendado_em IS NOT NULL
  QUALIFY ROW_NUMBER() OVER (PARTITION BY id_agendamento ORDER BY agendado_em DESC) = 1
),
leitura_tisaude AS (   -- hora da última leitura do TI Saúde na base da clínica (~20h30)
  SELECT TIMESTAMP(MAX(data_atualizacao), 'America/Sao_Paulo') AS em FROM `vertical-theory-489419-a7.gold.atendimentos`
),
orig_tisaude AS (   -- 12/12/2026: dia original de marcação de cada agendamento (ver cabeçalho)
  SELECT id, MIN(DATE(marcacao)) OVER (ORDER BY id DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS data_original
  FROM `vertical-theory-489419-a7.gold.atendimentos`
  WHERE id IS NOT NULL AND DATE(marcacao) >= DATE '2026-10-01'
),
marc AS (
  -- 09/12/2026 (clínica): a base do TI Saúde é lida ~20h30; o que a Celeste marca depois só entra na leitura seguinte.
  -- (1) da base: o contato vem do registro da Celeste pelo número do agendamento (12/12/2026: é o lead da conversa, mesmo quando
  --     a consulta é de outra pessoa com celular próprio) ou, sem registro, do celular do cadastro; (2) marcado pela Celeste DEPOIS da última leitura e ainda fora da base: vale o registro dela
  --     até a leitura seguinte (aí a base assume; status e cancelamento vêm da base). Comparecimento e venda só pela base.
  -- 12/12/2026: uma linha por AGENDAMENTO (consulta), numeradas por contato na ordem em que foram marcadas.
  -- 18/12/2026 (clínica): REMARCAÇÃO no mesmo dia (mesmo paciente do TI Saúde, mesmo contato, mesmo dia de marcação) conta UMA vez,
  -- fica o último agendamento (maior id), como no relatório de agendamentos. Caso: paciente desmarcou a Dra. e marcou o Dr. 7 min depois.
  -- Consulta de OUTRA pessoa na mesma conversa (outro paciente) continua contando.
  SELECT * EXCEPT (id_paciente), ROW_NUMBER() OVER (PARTITION BY contato ORDER BY data_marcacao, marcado_em, id_agendamento) AS ordem
  FROM (SELECT * FROM (
    SELECT
      COALESCE(ac.contato, CONCAT('55', NULLIF(REGEXP_REPLACE(CAST(a.celular_sem_ddd AS STRING), r'[^0-9]', ''), ''))) AS contato,
      a.id AS id_agendamento,
      IF(DATE(a.marcacao) >= DATE '2026-12-01' AND o.data_original < DATE(a.marcacao),
         TIMESTAMP(DATETIME(o.data_original, TIME '23:59:59'), 'America/Sao_Paulo'),   -- editado depois: vale o fim do dia original
         COALESCE(a.marcacao_hora, TIMESTAMP(DATETIME(DATE(a.marcacao), TIME '23:59:59'), 'America/Sao_Paulo'))) AS marcado_em,
      IF(DATE(a.marcacao) >= DATE '2026-12-01' AND o.data_original < DATE(a.marcacao), o.data_original, DATE(a.marcacao)) AS data_marcacao,
      DATE(a.data) AS data_consulta, a.status, a.idPcte AS id_paciente
    FROM `vertical-theory-489419-a7.gold.atendimentos` a
    LEFT JOIN agend_celeste ac ON ac.id_agendamento = a.id
    LEFT JOIN orig_tisaude o ON o.id = a.id
    WHERE UPPER(a.marcadopor) = 'CELESTE MARIA'
      AND DATE(a.marcacao) >= DATE '2026-10-28'
      AND a.tipo_procedimento IS DISTINCT FROM 'PC - AVALIAÇÃO'
      AND NOT REGEXP_CONTAINS(UPPER(COALESCE(a.nome, '')), r'\bTESTE\b')   -- 09/12/2026: agendamento de teste da Celeste ("TESTE API STATUS - APAGAR")
      AND DATE(a.marcacao) <= CURRENT_DATE('America/Sao_Paulo')   -- até hoje (08/12/2026)
    UNION ALL
    SELECT ac.contato, ac.id_agendamento, ac.agendado_em, DATE(ac.agendado_em, 'America/Sao_Paulo'), ac.data_consulta, CAST(NULL AS INT64), CAST(NULL AS INT64)
    FROM agend_celeste ac
    WHERE FALSE   -- 18/12/2026: desligado; o funil vai só até a última carga do TI Saúde (corte), então não há marcação 'depois da leitura'
      AND ac.agendado_em > (SELECT em FROM leitura_tisaude)
      AND ac.id_agendamento NOT IN (SELECT id FROM `vertical-theory-489419-a7.gold.atendimentos` WHERE id IS NOT NULL)
  )
  WHERE contato NOT IN (SELECT contato FROM teste)
  QUALIFY ROW_NUMBER() OVER (PARTITION BY contato, data_marcacao, COALESCE(CAST(id_paciente AS STRING), CAST(id_agendamento AS STRING))
                             ORDER BY id_agendamento DESC) = 1)
),
marc_lead AS (   -- a 1ª consulta de cada contato: é a linha do lead no funil (template que levou a ela, status 'Agendado', venda)
  SELECT contato, marcado_em, data_marcacao, data_consulta,
    COALESCE(status IN (2, 5), FALSE) AS compareceu,
    IF(status IN (2, 5), data_consulta, NULL) AS data_comparecimento
  FROM marc
  WHERE ordem = 1
),
marc_extra AS (   -- 12/12/2026: as demais consultas do mesmo contato (linhas 'Consulta adicional')
  SELECT contato, data_marcacao, data_consulta,
    COALESCE(status IN (2, 5), FALSE) AS compareceu,
    IF(status IN (2, 5), data_consulta, NULL) AS data_comparecimento
  FROM marc
  WHERE ordem > 1
),
marc_atrib AS (
  SELECT ml.*, e.wamid
  FROM marc_lead ml
  JOIN envios_ord e ON e.contato = ml.contato AND e.enviado_em <= ml.marcado_em
  QUALIFY ROW_NUMBER() OVER (PARTITION BY ml.contato ORDER BY e.enviado_em DESC) = 1
),
vendas AS (
  SELECT CONCAT('55', REGEXP_REPLACE(CAST(v.celular AS STRING), r'[^0-9]', '')) AS contato,
    DATE(v.data_venda) AS data_venda, v.valor_total, v.macro_produto
  FROM `vertical-theory-489419-a7.silver.vendas` v
  WHERE v.tipo_consulta = 'RESGATE' AND UPPER(v.marcadopor) = 'CELESTE MARIA' AND DATE(v.data_venda) >= DATE '2026-10-28'
    AND DATE(v.data_venda) <= DATE((SELECT em FROM corte), 'America/Sao_Paulo')   -- até hoje (08/12/2026)
),
venda_lead AS (
  SELECT ma.contato,
    LOGICAL_OR(v.macro_produto != 'CONSULTA') AS teve_venda,       -- mesma regra do funil: venda = algo além da consulta
    MIN(IF(v.macro_produto != 'CONSULTA', v.data_venda, NULL)) AS data_venda,
    SUM(v.valor_total) AS faturamento
  FROM marc_lead ma   -- 09/12/2026: todas as marcações (com ou sem template antes), não só as atribuídas a um envio
  JOIN vendas v ON v.contato = ma.contato AND v.data_venda >= ma.data_marcacao
  GROUP BY ma.contato
),
entrega AS (
  SELECT _id AS wamid, status AS status_entrega FROM `vertical-theory-489419-a7.ia_atendimento.status_entrega`
),
-- linhas de envio
linhas_envio AS (
  SELECT e.contato, e.codigo, e.template, e.enviado_em, e.wamid, e.motivo_envio, e.envio_na_etapa, TRUE AS chamado,
    pr.primeira_resposta_em, pr.primeiro_botao, pr.mensagens_do_lead, ent.status_entrega
  FROM envios_ord e
  LEFT JOIN primeira_resp pr ON pr.wamid = e.wamid
  LEFT JOIN entrega ent ON ent.wamid = e.wamid
),
-- leads da base que nunca receberam T1
t1_sem_envio AS (
  SELECT d.contato, 'T1' AS codigo
  FROM disp d
  WHERE d.contato NOT IN (SELECT contato FROM teste)
    AND d.contato NOT IN (SELECT contato FROM envios WHERE codigo = 'T1')
),
-- leads parados numa etapa da esteira, já no prazo da seguinte, que ainda não a receberam (disponibilizados para ela)
ultima_esteira AS (
  SELECT le.contato, le.codigo, le.enviado_em, le.primeira_resposta_em
  FROM linhas_envio le JOIN etapas et ON et.codigo = le.codigo
  QUALIFY ROW_NUMBER() OVER (PARTITION BY le.contato ORDER BY le.enviado_em DESC) = 1
),
aguardando AS (
  SELECT u.contato, prox.codigo
  FROM ultima_esteira u
  JOIN etapas prox ON prox.anterior = u.codigo
  WHERE u.primeira_resposta_em IS NULL
    AND u.contato NOT IN (SELECT contato FROM optout)
    AND u.contato NOT IN (SELECT contato FROM marc_lead)
    AND DATE_DIFF(CURRENT_DATE('America/Sao_Paulo'), DATE(u.enviado_em, 'America/Sao_Paulo'), DAY) >= prox.prazo_dias   -- até hoje (08/12/2026)
),
tl_lead AS (   -- primeira mensagem escrita de cada lead depois de um template, e o último envio antes dela
  -- 09/12/2026 (clínica): conta também quem clicou no botão e DEPOIS escreveu (antes só contava se a 1ª resposta ao template
  -- era escrita; os 3 agendados de 08/12 clicaram e depois conversaram, e ficavam fora de 'Com interação')
  SELECT t.contato, t.em, eo.wamid AS wamid_resposta
  FROM (SELECT contato, MIN(recebido_em) AS em FROM escrita_pos_template GROUP BY contato) t
  JOIN envios_ord eo ON eo.contato = t.contato AND eo.enviado_em <= t.em
  QUALIFY ROW_NUMBER() OVER (PARTITION BY t.contato ORDER BY eo.enviado_em DESC) = 1
),
tl_atrib AS (   -- último envio da esteira (T1, T2 ou T3) antes dessa resposta; sem nenhum, fica no próprio envio respondido
  SELECT t.contato, COALESCE(e.wamid, t.wamid_resposta) AS wamid
  FROM tl_lead t
  LEFT JOIN (
    SELECT eo.contato, eo.wamid, eo.enviado_em
    FROM envios_ord eo
    LEFT JOIN `vertical-theory-489419-a7.ia_atendimento.templates_de_para` dpe ON dpe.codigo = eo.codigo AND dpe.template = eo.template
    WHERE COALESCE(dpe.etapa, eo.codigo) IN ('T1', 'T2', 'T3')
  ) e ON e.contato = t.contato AND e.enviado_em <= t.em
  QUALIFY ROW_NUMBER() OVER (PARTITION BY t.contato ORDER BY e.enviado_em DESC NULLS LAST) = 1
),
interagiu AS (   -- 09/12/2026 (clínica): MESMA regra da coluna Texto Livre / 'Com interação' da tabela (tl_atrib), para o
  -- 'Em conversa - Interagiu' do gráfico bater com ela. Antes: qualquer mensagem escrita, inclusive conversa da recepção copiada
  -- para a Celeste e mensagem escrita depois de clicar no botão (que a coluna não conta)
  SELECT DISTINCT contato FROM tl_atrib
),
-- 06/11/2026 (clínica, só na tabela): lead em 'Irá nos retornar' ou 'Agora não' que voltou a mandar mensagem depois desse status
-- conta como em conversa. Momento do status: 'Agora não' → conversas.agora_nao_em; 'Irá nos retornar' → última chamada da Celeste
-- com atualizar_status (chamadas_ia). Sem o momento gravado, o status fica como está.
conv_atual AS (
  SELECT _id AS conversa_id, CAST(contato AS STRING) AS contato, agora_nao_em, status_em
  FROM `vertical-theory-489419-a7.ia_atendimento.conversas`
  WHERE NOT COALESCE(teste, FALSE)
  QUALIFY ROW_NUMBER() OVER (PARTITION BY contato ORDER BY criado_em DESC) = 1
),
status_ia_celeste AS (
  SELECT ch.conversa_id, MAX(ch.em) AS em
  FROM `vertical-theory-489419-a7.ia_atendimento.chamadas_ia` ch, UNNEST(JSON_QUERY_ARRAY(ch.ferramentas)) f
  WHERE JSON_VALUE(f, '$.nome') = 'atualizar_status' AND ch.em <= (SELECT em FROM corte)
  GROUP BY ch.conversa_id
),
ultima_msg_lead AS (
  SELECT contato, MAX(recebido_em) AS em FROM msgs_lead GROUP BY contato
),
status_lead AS (   -- status do painel (leads.status_ia), com 'Em conversa - Interagiu' para quem escreveu texto livre até D-1
  SELECT contato,
    CASE
      WHEN contato IN (SELECT contato FROM marc_lead) THEN 'Agendado'   -- 09/12/2026 (usuário): quem marcou consulta com a Celeste aparece como Agendado, qualquer que seja o status no painel
      WHEN status_base = 'Em conversa' AND interagiu THEN 'Em conversa - Interagiu'
      ELSE status_base
    END AS status_lead
  FROM (
    SELECT CAST(l.celular AS STRING) AS contato, it.contato IS NOT NULL AS interagiu,
      CASE
        WHEN l.opt_out THEN 'Não quer (opt-out)'
        WHEN l.status_ia IN ('Irá nos retornar', 'Agora não')
         AND uml.em > COALESCE(IF(l.status_ia = 'Agora não', ca.agora_nao_em, sic.em), ca.status_em) THEN 'Em conversa'   -- voltou a escrever
        ELSE COALESCE(l.status_ia, 'Não contatado')
      END AS status_base
    FROM `vertical-theory-489419-a7.ia_atendimento.leads` l
    LEFT JOIN interagiu it ON it.contato = CAST(l.celular AS STRING)
    LEFT JOIN conv_atual ca ON ca.contato = CAST(l.celular AS STRING)
    LEFT JOIN status_ia_celeste sic ON sic.conversa_id = ca.conversa_id
    LEFT JOIN ultima_msg_lead uml ON uml.contato = CAST(l.celular AS STRING)
  )
),
-- 18/12/2026 (clínica: "preciso do funil completo da Celeste, novo e perdido tudo junto na mesma coluna"): o LEAD NOVO (chegou e
-- foi direto para a Celeste, sem template) passa a ser um lead do funil como os outros: disponibilizado no dia em que chegou,
-- CHAMADO quando a Celeste mandou a 1ª mensagem (Leads Chamados sobe com os leads novos, decisão da clínica), entregue junto,
-- RESPONDEU / texto livre quando escreveu depois da 1ª mensagem dela (antes de qualquer template). Linha na etapa T1 com
-- codigo_fluxo 'Lead novo'. Se ele cai na esteira e recebe template, as linhas do template seguem normais; as contagens são de
-- lead distinto, então ele conta uma vez só.
ln_base AS (
  SELECT CAST(c.contato AS STRING) AS contato, MIN(c.lead_novo_em) AS lead_novo_em,
    MIN(IF(m.direcao = 'celeste' AND m.recebido_em >= c.lead_novo_em, m.recebido_em, NULL)) AS primeira_celeste_em,
    ARRAY_AGG(c.status IGNORE NULLS ORDER BY c.lead_novo_em DESC LIMIT 1)[SAFE_OFFSET(0)] AS status_conversa
  FROM `vertical-theory-489419-a7.ia_atendimento.conversas` c
  CROSS JOIN corte k
  LEFT JOIN `vertical-theory-489419-a7.ia_atendimento.mensagens` m ON m._pai_id = c._id AND m.recebido_em <= k.em
  WHERE c.lead_novo = TRUE AND NOT COALESCE(c.teste, FALSE) AND c.lead_novo_em IS NOT NULL AND c.lead_novo_em <= (SELECT em FROM corte)
    AND CAST(c.contato AS STRING) NOT IN (SELECT contato FROM teste)
  GROUP BY 1
),
ln_resp AS (   -- 1ª mensagem do lead depois da 1ª mensagem da Celeste (e antes do 1º template, se houver)
  SELECT b.contato, MIN(ml.recebido_em) AS primeira_resposta_em, COUNT(*) AS qtd
  FROM ln_base b
  JOIN msgs_lead ml ON ml.contato = b.contato AND ml.recebido_em > b.primeira_celeste_em
  LEFT JOIN (SELECT contato, MIN(enviado_em) AS pe FROM envios GROUP BY contato) e ON e.contato = b.contato
  WHERE e.pe IS NULL OR ml.recebido_em < e.pe
  GROUP BY 1
),
ln_linha AS (
  SELECT b.*, r.primeira_resposta_em, r.qtd FROM ln_base b LEFT JOIN ln_resp r ON r.contato = b.contato
),
em_uso AS (   -- versão em uso de cada etapa (para as linhas sem envio)
  SELECT codigo, template FROM `vertical-theory-489419-a7.ia_atendimento.templates_de_para` WHERE em_uso
),
linhas AS (
  SELECT * FROM linhas_envio
  UNION ALL
  SELECT contato, codigo, NULL, NULL, NULL, NULL, NULL, FALSE, NULL, NULL, NULL, NULL FROM t1_sem_envio
  UNION ALL
  SELECT contato, codigo, NULL, NULL, NULL, NULL, NULL, FALSE, NULL, NULL, NULL, NULL FROM aguardando
),
saida AS (
SELECT
  l.contato,
  COALESCE(sl.status_lead, 'Não contatado') AS status_lead,
  d.data_disponibilizacao,
  DATE_TRUNC(d.data_disponibilizacao, MONTH) AS mes_disponibilizacao,
  COALESCE(dp.etapa, l.codigo) AS etapa,
  COALESCE(dp.etapa_ordem, et.ordem) AS etapa_ordem,
  l.codigo AS codigo_fluxo,
  l.template,
  dp.versao,
  COALESCE(dp.rotulo_versao, IF(l.template IS NULL, NULL, CONCAT(l.codigo, ' · ', l.template, ' (fora do de-para)'))) AS rotulo_versao,
  dp.categoria,
  l.motivo_envio,
  l.envio_na_etapa,
  -- funil
  TRUE AS disponibilizado,
  l.chamado,
  l.enviado_em,
  DATE(l.enviado_em, 'America/Sao_Paulo') AS data_envio,
  DATE_TRUNC(DATE(l.enviado_em, 'America/Sao_Paulo'), MONTH) AS mes_envio,
  l.status_entrega,
  l.status_entrega IN ('delivered', 'read') AS entregue,
  l.status_entrega = 'read' AS lido,
  l.status_entrega = 'failed' AS falhou,
  l.primeira_resposta_em IS NOT NULL AS respondeu,
  l.primeira_resposta_em,
  ROUND(TIMESTAMP_DIFF(l.primeira_resposta_em, l.enviado_em, MINUTE) / 60, 1) AS horas_ate_resposta,
  l.primeiro_botao AS botao_clicado,
  CASE
    WHEN l.primeira_resposta_em IS NULL THEN NULL
    WHEN l.primeiro_botao IS NULL THEN 'Texto livre'
    WHEN STRPOS(CONCAT(' | ', dp.botoes_com_interesse, ' | '), CONCAT(' | ', l.primeiro_botao, ' | ')) > 0 THEN 'Com interesse (botão)'
    WHEN STRPOS(CONCAT(' | ', dp.botoes_sem_interesse, ' | '), CONCAT(' | ', l.primeiro_botao, ' | ')) > 0 THEN 'Sem interesse (botão)'
    ELSE 'Outro botão'
  END AS tipo_resposta,
  COALESCE(STRPOS(CONCAT(' | ', dp.botoes_com_interesse, ' | '), CONCAT(' | ', l.primeiro_botao, ' | ')) > 0, FALSE) AS com_interesse,
  COALESCE(STRPOS(CONCAT(' | ', dp.botoes_sem_interesse, ' | '), CONCAT(' | ', l.primeiro_botao, ' | ')) > 0, FALSE) AS sem_interesse,
  ta.wamid IS NOT NULL AS texto_livre,   -- 13/11/2026: uma vez por lead, no último template da esteira antes da resposta escrita
  l.mensagens_do_lead,
  -- resultado (só na etapa a que a marcação foi atribuída)
  ma.contato IS NOT NULL AS marcou,
  ma.data_marcacao,
  ma.data_consulta,
  ma.contato IS NOT NULL AND DATE_TRUNC(ma.data_consulta, MONTH) = DATE_TRUNC(ma.data_marcacao, MONTH) AS consulta_no_mes_da_marcacao,
  ma.contato IS NOT NULL AND (ma.data_consulta < CURRENT_DATE('America/Sao_Paulo') OR COALESCE(ma.compareceu, FALSE)) AS consulta_decorrida,   -- 09/12: consulta de hoje já atendida conta como decorrida (senão comparecimentos > decorridas)
  COALESCE(ma.compareceu, FALSE) AS compareceu,
  ma.data_comparecimento,
  COALESCE(vl.teve_venda, FALSE) AS teve_venda,
  vl.data_venda,
  COALESCE(vl.faturamento, 0) AS faturamento,
  DATE((SELECT em FROM corte), 'America/Sao_Paulo') AS dados_ate,   -- 18/12/2026: dia da última carga do TI Saúde
  CURRENT_TIMESTAMP() AS calculado_em,
  CAST(NULL AS DATE) AS data_na_base
FROM linhas l
LEFT JOIN disp d ON d.contato = l.contato
LEFT JOIN etapas et ON et.codigo = l.codigo
LEFT JOIN em_uso eu ON eu.codigo = l.codigo
LEFT JOIN `vertical-theory-489419-a7.ia_atendimento.templates_de_para` dp
  ON dp.codigo = l.codigo AND dp.template = COALESCE(l.template, eu.template)   -- sem envio: versão em uso
LEFT JOIN marc_atrib ma ON ma.wamid = l.wamid
LEFT JOIN venda_lead vl ON vl.contato = ma.contato
LEFT JOIN status_lead sl ON sl.contato = l.contato
LEFT JOIN tl_atrib ta ON ta.wamid = l.wamid
UNION ALL
-- linhas 'Base': o lead esteve na base da Celeste naquele mês (mesma ordem de colunas do SELECT acima)
SELECT
  b.contato, COALESCE(sl.status_lead, 'Não contatado'), d.data_disponibilizacao, DATE_TRUNC(d.data_disponibilizacao, MONTH),
  'Base', 99, NULL, NULL, NULL, NULL, NULL, NULL, NULL,                       -- etapa … envio_na_etapa
  TRUE, FALSE, NULL, NULL, NULL, NULL,                                         -- disponibilizado … status_entrega
  FALSE, FALSE, FALSE, FALSE, NULL, NULL, NULL, NULL,                          -- entregue … tipo_resposta
  FALSE, FALSE, FALSE, NULL,                                                   -- com_interesse … mensagens_do_lead
  FALSE, NULL, NULL, FALSE, FALSE, FALSE, NULL, FALSE, NULL, 0,                -- marcou … faturamento
  DATE((SELECT em FROM corte), 'America/Sao_Paulo'), CURRENT_TIMESTAMP(), b.data_na_base
FROM base_mes b
LEFT JOIN disp d ON d.contato = b.contato
LEFT JOIN status_lead sl ON sl.contato = b.contato
UNION ALL
-- 09/12/2026 (clínica: "a marcação tem que vir do TI Saúde, não importa se está na base ou não"): marcação da Celeste sem
-- template antes (indicação, contato liberado pela equipe, lead que escreveu sozinho). Etapa T1 (codigo_fluxo 'Sem template');
-- chamado e disponibilizado FALSE (não mudam chamados nem disponibilizados), marcou TRUE.
SELECT
  ms.contato, COALESCE(sl.status_lead, 'Agendado'),
  COALESCE(d.data_disponibilizacao, DATE(ml.primeira, 'America/Sao_Paulo'), ms.data_marcacao),   -- 09/12: fora da base, a data é o 1º contato do lead (entra no filtro do mês)
  DATE_TRUNC(COALESCE(d.data_disponibilizacao, DATE(ml.primeira, 'America/Sao_Paulo'), ms.data_marcacao), MONTH),
  -- 14/12/2026 (clínica): consulta marcada por quem a Celeste atendeu como LEAD NOVO (chegou e foi direto para ela, sem template)
  -- tem codigo_fluxo 'Lead novo' (de manhã ficava fora da matriz, etapa_ordem 98; à noite a clínica pediu na coluna T1). Chamados não mudam.
  -- Se o lead novo não marca em 24 h, entra na esteira, recebe o T1 e a marcação dele passa a ser a linha normal do template.
  'T1', 1, IF(ln.contato IS NOT NULL, 'Lead novo', 'Sem template'),   -- 14/12/2026 (noite, clínica): lead novo também na coluna T1 (a tabela do Power BI só mostra T1–T3)
  NULL, NULL, NULL, NULL, NULL, NULL,   -- etapa … envio_na_etapa (09/12: 'Sem template' fica na coluna T1 do Power BI; codigo_fluxo identifica)
  ln.contato IS NOT NULL, COALESCE(ln.primeira_celeste_em IS NOT NULL, FALSE), ln.primeira_celeste_em,   -- 18/12: lead novo = disponibilizado e chamado
  COALESCE(DATE(ln.primeira_celeste_em, 'America/Sao_Paulo'), DATE(ml.primeira, 'America/Sao_Paulo'), ms.data_marcacao),
  DATE_TRUNC(COALESCE(DATE(ln.primeira_celeste_em, 'America/Sao_Paulo'), DATE(ml.primeira, 'America/Sao_Paulo'), ms.data_marcacao), MONTH),
  NULL,                                                                        -- disponibilizado … status_entrega (data_envio = 1ª msg da Celeste ao lead novo / 1º contato)
  COALESCE(ln.primeira_celeste_em IS NOT NULL, FALSE), FALSE, FALSE,          -- entregue, lido, falhou
  COALESCE(ln.primeira_resposta_em IS NOT NULL, FALSE), ln.primeira_resposta_em,
  ROUND(TIMESTAMP_DIFF(ln.primeira_resposta_em, ln.primeira_celeste_em, MINUTE) / 60, 1), NULL,
  IF(ln.primeira_resposta_em IS NOT NULL, 'Texto livre', NULL),               -- respondeu … tipo_resposta
  FALSE, FALSE, IF(ln.contato IS NOT NULL, ln.primeira_resposta_em IS NOT NULL, ml.contato IS NOT NULL), COALESCE(ln.qtd, ml.qtd),   -- texto_livre: lead novo = escreveu depois da 1ª msg da Celeste
  TRUE, ms.data_marcacao, ms.data_consulta,
  DATE_TRUNC(ms.data_consulta, MONTH) = DATE_TRUNC(ms.data_marcacao, MONTH),
  ms.data_consulta < CURRENT_DATE('America/Sao_Paulo') OR COALESCE(ms.compareceu, FALSE),
  COALESCE(ms.compareceu, FALSE), ms.data_comparecimento,
  COALESCE(vl.teve_venda, FALSE), vl.data_venda, COALESCE(vl.faturamento, 0),
  DATE((SELECT em FROM corte), 'America/Sao_Paulo'), CURRENT_TIMESTAMP(), CAST(NULL AS DATE)
FROM marc_lead ms
LEFT JOIN disp d ON d.contato = ms.contato
LEFT JOIN venda_lead vl ON vl.contato = ms.contato
LEFT JOIN status_lead sl ON sl.contato = ms.contato
LEFT JOIN (SELECT contato, MIN(recebido_em) AS primeira, COUNT(*) AS qtd FROM msgs_lead GROUP BY contato) ml ON ml.contato = ms.contato
LEFT JOIN ln_linha ln ON ln.contato = ms.contato   -- 18/12/2026: era a lista de contatos lead novo; agora traz o funil dele
WHERE ms.contato NOT IN (SELECT contato FROM marc_atrib)
UNION ALL
-- 18/12/2026: lead novo SEM marcação fora de template (não marcou, ou marcou depois de um template: a marcação fica na linha do
-- template). Uma linha T1 'Lead novo' com disponibilizado/chamado/entregue/respondeu; marcou FALSE.
SELECT
  ln.contato, COALESCE(sl.status_lead, ln.status_conversa, 'Em conversa'),
  DATE(ln.lead_novo_em, 'America/Sao_Paulo'), DATE_TRUNC(DATE(ln.lead_novo_em, 'America/Sao_Paulo'), MONTH),
  'T1', 1, 'Lead novo', NULL, NULL, NULL, NULL, NULL, NULL,                   -- etapa … envio_na_etapa
  TRUE, ln.primeira_celeste_em IS NOT NULL, ln.primeira_celeste_em,
  DATE(COALESCE(ln.primeira_celeste_em, ln.lead_novo_em), 'America/Sao_Paulo'),
  DATE_TRUNC(DATE(COALESCE(ln.primeira_celeste_em, ln.lead_novo_em), 'America/Sao_Paulo'), MONTH), NULL,   -- disponibilizado … status_entrega
  ln.primeira_celeste_em IS NOT NULL, FALSE, FALSE,
  ln.primeira_resposta_em IS NOT NULL, ln.primeira_resposta_em,
  ROUND(TIMESTAMP_DIFF(ln.primeira_resposta_em, ln.primeira_celeste_em, MINUTE) / 60, 1), NULL,
  IF(ln.primeira_resposta_em IS NOT NULL, 'Texto livre', NULL),               -- entregue … tipo_resposta
  FALSE, FALSE, ln.primeira_resposta_em IS NOT NULL, ln.qtd,                  -- com_interesse … mensagens_do_lead
  FALSE, NULL, NULL, FALSE, FALSE, FALSE, NULL, FALSE, NULL, 0,                -- marcou … faturamento
  DATE((SELECT em FROM corte), 'America/Sao_Paulo'), CURRENT_TIMESTAMP(), CAST(NULL AS DATE)
FROM ln_linha ln
LEFT JOIN status_lead sl ON sl.contato = ln.contato
WHERE ln.contato NOT IN (SELECT contato FROM marc_lead WHERE contato NOT IN (SELECT contato FROM marc_atrib))
),
tudo AS (
SELECT * FROM saida
UNION ALL
-- 12/12/2026: consulta a mais do mesmo contato (ver cabeçalho). Cópia da linha em que o lead marcou, só com os dados da consulta.
SELECT s.* REPLACE (
    'Consulta adicional' AS codigo_fluxo,
    IF(FALSE, s.motivo_envio, NULL) AS motivo_envio, IF(FALSE, s.envio_na_etapa, NULL) AS envio_na_etapa,
    FALSE AS disponibilizado, FALSE AS chamado, IF(FALSE, s.enviado_em, NULL) AS enviado_em,
    IF(FALSE, s.status_entrega, NULL) AS status_entrega, FALSE AS entregue, FALSE AS lido, FALSE AS falhou,
    FALSE AS respondeu, IF(FALSE, s.primeira_resposta_em, NULL) AS primeira_resposta_em,
    IF(FALSE, s.horas_ate_resposta, NULL) AS horas_ate_resposta, IF(FALSE, s.botao_clicado, NULL) AS botao_clicado,
    IF(FALSE, s.tipo_resposta, NULL) AS tipo_resposta, FALSE AS com_interesse, FALSE AS sem_interesse, FALSE AS texto_livre,
    IF(FALSE, s.mensagens_do_lead, NULL) AS mensagens_do_lead,
    TRUE AS marcou, x.data_marcacao AS data_marcacao, x.data_consulta AS data_consulta,
    DATE_TRUNC(x.data_consulta, MONTH) = DATE_TRUNC(x.data_marcacao, MONTH) AS consulta_no_mes_da_marcacao,
    x.data_consulta < CURRENT_DATE('America/Sao_Paulo') OR x.compareceu AS consulta_decorrida,
    x.compareceu AS compareceu, x.data_comparecimento AS data_comparecimento,
    FALSE AS teve_venda, IF(FALSE, s.data_venda, NULL) AS data_venda, 0 AS faturamento)
FROM marc_extra x
JOIN saida s ON s.contato = x.contato AND s.marcou
),
-- 14/12/2026 (clínica: "por que retorno combinado não aparece no Funil - Celeste?" / "pode colocar no T1"): a tabela do Power BI só
-- mostra as etapas T1–T3 (filtro etapa_ordem < 5). Consulta marcada depois de um template de fora da esteira (retorno combinado,
-- recontato, retomada de conversa) ficava escondida. De 01/12/2026 em diante ela vai para a coluna T1: a linha do envio continua
-- na etapa dela SEM a marcação (chamado, entrega e resposta não mudam de lugar: Leads Chamados não muda) e nasce uma linha em T1
-- só com a consulta (chamado/disponibilizado/respondeu FALSE, codigo_fluxo do template). Out/nov ficam como publicados.
marcado AS (
  SELECT *, COALESCE(marcou AND etapa_ordem BETWEEN 4 AND 97 AND data_marcacao >= DATE '2026-12-01', FALSE) AS fora_da_matriz FROM tudo
)
SELECT * EXCEPT (fora_da_matriz) REPLACE (
    IF(fora_da_matriz, FALSE, marcou) AS marcou, IF(fora_da_matriz, NULL, data_marcacao) AS data_marcacao,
    IF(fora_da_matriz, NULL, data_consulta) AS data_consulta,
    IF(fora_da_matriz, FALSE, consulta_no_mes_da_marcacao) AS consulta_no_mes_da_marcacao,
    IF(fora_da_matriz, FALSE, consulta_decorrida) AS consulta_decorrida, IF(fora_da_matriz, FALSE, compareceu) AS compareceu,
    IF(fora_da_matriz, NULL, data_comparecimento) AS data_comparecimento, IF(fora_da_matriz, FALSE, teve_venda) AS teve_venda,
    IF(fora_da_matriz, NULL, data_venda) AS data_venda, IF(fora_da_matriz, 0, faturamento) AS faturamento)
FROM marcado
UNION ALL
SELECT * EXCEPT (fora_da_matriz) REPLACE (
    'T1' AS etapa, 1 AS etapa_ordem,
    IF(FALSE, motivo_envio, NULL) AS motivo_envio, IF(FALSE, envio_na_etapa, NULL) AS envio_na_etapa,
    FALSE AS disponibilizado, FALSE AS chamado, IF(FALSE, enviado_em, NULL) AS enviado_em,
    IF(FALSE, status_entrega, NULL) AS status_entrega, FALSE AS entregue, FALSE AS lido, FALSE AS falhou,
    FALSE AS respondeu, IF(FALSE, primeira_resposta_em, NULL) AS primeira_resposta_em,
    IF(FALSE, horas_ate_resposta, NULL) AS horas_ate_resposta, IF(FALSE, botao_clicado, NULL) AS botao_clicado,
    IF(FALSE, tipo_resposta, NULL) AS tipo_resposta, FALSE AS com_interesse, FALSE AS sem_interesse, FALSE AS texto_livre,
    IF(FALSE, mensagens_do_lead, NULL) AS mensagens_do_lead)
FROM marcado
WHERE fora_da_matriz
