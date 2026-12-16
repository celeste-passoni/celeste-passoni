-- vw_leads_perdidos_segmentacao (04/12/2026, decisão da clínica): de quem é cada Lead Perdido.
-- Grão: 1 linha por celular (o lead mais recente do número), só de quem JÁ É lead perdido pela regra nova.
-- Regra nova:
--   * Lead perdido = criado há 24 HORAS CORRIDAS ou mais e sem agendamento (antes: 3º dia útil, coluna dentro_2_dias_uteis).
--   * Celular de final 0, 1, 2, 3 ou 4 → Celeste (14/12/2026, clínica: entrou o final 4; de 04/12 a 13/12 eram 0 a 3). 07/12/2026 (clínica): a rotina roda às 11h e às 20h, todos os dias, e cada lead
--     entra na primeira rodada depois de completar 24 h, sem olhar o final. `hora_envio` só vale para o ESTOQUE no primeiro dia
--     (metade às 11h, finais 0 e 1; metade às 20h, finais 2 e 3).
--   * Celular de final 5 a 9 → atendente de resgate (sem horário fixo) ATÉ 16/12/2026. 16/12/2026 (clínica): a partir de 17/12/2026
--     a Celeste fica com todos os finais (0 a 9). A coluna `desde` da regra liga os finais 5 a 9 sozinha na virada do dia.
-- Mesmos filtros da frente 'Perdidos' do funil de resgate: agendou = não, participou_acao_lead_perdidos = não, status do
-- sistema web diferente de 'Não quer', 1 linha por celular. Ficam fora também: quem pediu para sair à Celeste (opt-out),
-- números de teste e celular sem DDD + número.
-- Janela: criados nos últimos 4 meses (a frente humana de hoje vai até 3 meses e a da Celeste de 3 a 4); a coluna faixa_idade separa.
-- Colunas *_regra_anterior mostram como o funil classifica o lead hoje, para comparar a transição.
-- A gold.leads é refeita às 21h11, 0h11 e 4h11 com dados até ~20h: o agendamento feito hoje ainda não aparece aqui (quem envia
-- confere o TI Saúde na hora). Nada aqui altera a gold.leads.
-- Gerada pelo espelho (celeste.jobs.espelho): view + tabela `leads_perdidos_segmentacao` (cópia física, para o Power BI).
WITH
regra AS (
  SELECT final_celular, responsavel, hora_envio, grupo FROM UNNEST([
    STRUCT(0 AS final_celular, 'Celeste' AS responsavel, 11 AS hora_envio, 'Celeste (finais 0 a 4)' AS grupo, DATE '2026-12-04' AS desde),
    STRUCT(1, 'Celeste', 11, 'Celeste (finais 0 a 4)', DATE '2026-12-04'),
    STRUCT(2, 'Celeste', 20, 'Celeste (finais 0 a 4)', DATE '2026-12-04'),
    STRUCT(3, 'Celeste', 20, 'Celeste (finais 0 a 4)', DATE '2026-12-04'),
    STRUCT(4, 'Celeste', 11, 'Celeste (finais 0 a 4)', DATE '2026-12-14'),
    STRUCT(5, 'Celeste', 11, 'Celeste (finais 5 a 9)', DATE '2026-12-17'),
    STRUCT(6, 'Celeste', 11, 'Celeste (finais 5 a 9)', DATE '2026-12-17'),
    STRUCT(7, 'Celeste', 11, 'Celeste (finais 5 a 9)', DATE '2026-12-17'),
    STRUCT(8, 'Celeste', 11, 'Celeste (finais 5 a 9)', DATE '2026-12-17'),
    STRUCT(9, 'Celeste', 11, 'Celeste (finais 5 a 9)', DATE '2026-12-17')])
  WHERE desde <= CURRENT_DATE('America/Sao_Paulo')
),
atendimento AS (   -- protocolo do atendimento no MarketZap (o id do lead é o id do atendimento): a Celeste localiza e move por ele
  SELECT id, ANY_VALUE(CAST(protocol AS STRING) HAVING MAX updated_at) AS protocolo
  FROM `vertical-theory-489419-a7.bronze.mktzap_historico_contatos`
  GROUP BY id
),
numeros_teste AS (
  SELECT DISTINCT CAST(contato AS STRING) AS contato FROM `vertical-theory-489419-a7.ia_atendimento.numeros_teste`
),
conversa_celeste AS (
  SELECT CAST(contato AS STRING) AS contato, status, opt_out, ultimo_template_em
  FROM `vertical-theory-489419-a7.ia_atendimento.conversas`
  WHERE (teste IS NULL OR teste = FALSE)
  QUALIFY ROW_NUMBER() OVER (PARTITION BY contato ORDER BY criado_em DESC) = 1
),
frescor AS (
  SELECT MAX(created_at) AS dados_ate FROM `vertical-theory-489419-a7.gold.leads`
),
leads AS (
  SELECT
    t.id AS lead_id,
    t.contact_id,
    t.nome,
    REGEXP_REPLACE(CAST(t.celular_sem_ddd AS STRING), r'[^0-9]', '') AS celular_sem_ddd,
    t.primeira_origem,
    (t.cpf IS NOT NULL AND TRIM(CAST(t.cpf AS STRING)) != '') AS tem_cpf,
    t.created_at AS criado_em,
    LOWER(CAST(t.dentro_2_dias_uteis AS STRING)) IN ('não', 'nao') AS perdido_regra_anterior,
    s.status AS status_sistemaweb,
    s.contatado AS contatado_sistemaweb,
    s.data_atualizacao AS atualizado_sistemaweb
  FROM `vertical-theory-489419-a7.gold.leads` t
  LEFT JOIN `vertical-theory-489419-a7.gold.sistemaweb_perdidos` s
    ON COALESCE(t.nome, '') = COALESCE(s.nome, '') AND COALESCE(CAST(t.celular_sem_ddd AS STRING), '') = COALESCE(s.contato, '')
  WHERE LOWER(CAST(t.agendou AS STRING)) IN ('não', 'nao')
    AND LOWER(CAST(t.participou_acao_lead_perdidos AS STRING)) = 'não'
    AND (s.status IS NULL OR s.status != 'Não quer')
    AND DATE(t.created_at, 'America/Sao_Paulo') >= DATE_SUB(CURRENT_DATE('America/Sao_Paulo'), INTERVAL 4 MONTH)
    AND t.created_at <= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR)   -- 24 horas corridas
  QUALIFY ROW_NUMBER() OVER (PARTITION BY t.celular_sem_ddd ORDER BY t.created_at DESC, s.data_atualizacao DESC) = 1
)
SELECT
  l.lead_id,
  a.protocolo,
  l.contact_id,
  l.nome,
  CONCAT('55', l.celular_sem_ddd) AS contato,
  l.celular_sem_ddd,
  SAFE_CAST(RIGHT(l.celular_sem_ddd, 1) AS INT64) AS final_celular,
  COALESCE(r.responsavel, 'Atendente') AS responsavel,
  r.hora_envio,
  COALESCE(r.grupo, 'Atendente (finais 5 a 9)') AS grupo,
  l.primeira_origem,
  l.tem_cpf,
  l.criado_em,
  DATETIME(l.criado_em, 'America/Sao_Paulo') AS criado_em_sp,
  DATETIME(TIMESTAMP_ADD(l.criado_em, INTERVAL 24 HOUR), 'America/Sao_Paulo') AS perdido_desde_sp,
  DATE_DIFF(CURRENT_DATE('America/Sao_Paulo'), DATE(l.criado_em, 'America/Sao_Paulo'), DAY) AS idade_dias,
  IF(DATE(l.criado_em, 'America/Sao_Paulo') >= DATE_SUB(CURRENT_DATE('America/Sao_Paulo'), INTERVAL 3 MONTH), 'Até 3 meses', 'De 3 a 4 meses') AS faixa_idade,
  l.perdido_regra_anterior,
  CASE
    WHEN NOT l.perdido_regra_anterior THEN 'Recepção (ainda não era perdido)'
    WHEN DATE(l.criado_em, 'America/Sao_Paulo') >= DATE_SUB(CURRENT_DATE('America/Sao_Paulo'), INTERVAL 3 MONTH) THEN 'Atendente'
    ELSE 'Celeste'
  END AS responsavel_regra_anterior,
  l.status_sistemaweb,
  COALESCE(l.contatado_sistemaweb, FALSE) AS contatado_sistemaweb,
  l.atualizado_sistemaweb,
  c.status AS status_celeste,
  c.ultimo_template_em AS celeste_ultimo_template_em,
  f.dados_ate,
  CURRENT_TIMESTAMP() AS gerado_em
FROM leads l
CROSS JOIN frescor f
LEFT JOIN atendimento a ON a.id = l.lead_id
LEFT JOIN regra r ON r.final_celular = SAFE_CAST(RIGHT(l.celular_sem_ddd, 1) AS INT64)
LEFT JOIN conversa_celeste c ON c.contato = CONCAT('55', l.celular_sem_ddd)
LEFT JOIN numeros_teste nt ON nt.contato = CONCAT('55', l.celular_sem_ddd)
WHERE LENGTH(l.celular_sem_ddd) IN (10, 11)
  AND nt.contato IS NULL
  AND COALESCE(c.opt_out, FALSE) = FALSE
