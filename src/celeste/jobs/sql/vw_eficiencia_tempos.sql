-- vw_eficiencia_tempos (10/12/2026, pedido da clínica): tempos de resposta turno a turno, desde 08/12/2026, para a página
-- "Eficiência por rodada" (Manhã × Noite). Grão: 1 linha por vez em que um lado esperou resposta e ela veio.
--   quem_respondeu = 'Celeste': do 1º recado do lead ainda sem resposta até a 1ª mensagem da Celeste (sem os lembretes, que não
--     são resposta); resposta_automatica = resposta fixa de botão ("Quero ver o vídeo" etc.), sem modelo.
--   quem_respondeu = 'Lead': da última mensagem da Celeste até a 1ª mensagem do lead (depois_do_clique: o lead já tinha clicado
--     no botão do template nessa janela; o próprio clique não conta como resposta). resposta_ao_template: clique ou template no meio.
-- periodo/etapa/origem: os da rodada em que a conversa está (último template antes do turno; sem template, 'Conversa já aberta'
-- com o período da 1ª mensagem da Celeste). periodo_do_turno: hora em que a mensagem que esperava resposta foi enviada.
-- Mesmas regras e mesmas CTEs de vw_eficiencia_rodadas.sql (copiadas; manter as duas iguais).
WITH
inicio AS (SELECT TIMESTAMP('2026-12-08 00:00:00', 'America/Sao_Paulo') AS em),
teste AS (
  SELECT contato FROM `vertical-theory-489419-a7.ia_atendimento.numeros_teste`
  UNION DISTINCT
  SELECT CAST(contato AS STRING) FROM `vertical-theory-489419-a7.ia_atendimento.conversas` WHERE teste
  UNION DISTINCT
  SELECT CAST(celular AS STRING) FROM `vertical-theory-489419-a7.ia_atendimento.leads` WHERE teste
),
optout AS (
  SELECT CAST(celular AS STRING) AS contato FROM `vertical-theory-489419-a7.ia_atendimento.leads` WHERE opt_out
  UNION DISTINCT
  SELECT CAST(contato AS STRING) FROM `vertical-theory-489419-a7.ia_atendimento.conversas` WHERE opt_out
),
envios_todos AS (
  SELECT
    CAST(l.celular AS STRING) AS contato,
    JSON_VALUE(x, '$.codigo') AS codigo,
    JSON_VALUE(x, '$.template') AS template,
    TIMESTAMP(JSON_VALUE(x, '$.em')) AS enviado_em
  FROM `vertical-theory-489419-a7.ia_atendimento.leads` l, UNNEST(JSON_QUERY_ARRAY(l.templates_enviados)) x
  WHERE JSON_VALUE(x, '$.codigo') IS NOT NULL
    AND CAST(l.celular AS STRING) NOT IN (SELECT contato FROM teste)
    AND TIMESTAMP(JSON_VALUE(x, '$.em')) <= CURRENT_TIMESTAMP()
),
envios AS (
  SELECT e.*, LEAD(e.enviado_em) OVER (PARTITION BY e.contato ORDER BY e.enviado_em) AS proximo_envio_em
  FROM envios_todos e
  QUALIFY e.enviado_em >= (SELECT em FROM inicio)
),
msgs AS (   -- conversa com a Celeste (sem a equipe, sem o que foi copiado da recepção, sem templates)
  SELECT m._id AS msg_id, CAST(c.contato AS STRING) AS contato, c._id AS conversa_id, m.direcao, m.recebido_em, m.botao, m.tipo,
    m.modelo, m.lembrete IS NOT NULL AS lembrete, COALESCE(m.pede_cadastro, FALSE) AS pede_cadastro
  FROM `vertical-theory-489419-a7.ia_atendimento.mensagens` m
  JOIN `vertical-theory-489419-a7.ia_atendimento.conversas` c ON c._id = m._pai_id
  WHERE m.direcao IN ('lead', 'celeste') AND m.recebido_em >= (SELECT em FROM inicio) AND m.recebido_em <= CURRENT_TIMESTAMP()
    AND NOT COALESCE(m.importada, FALSE) AND NOT COALESCE(c.teste, FALSE)
    AND CAST(c.contato AS STRING) NOT IN (SELECT contato FROM teste)
),
-- turnos: blocos de mensagens seguidas do mesmo lado; o tempo de resposta é o intervalo até o bloco seguinte
-- 18/12/2026 (clínica: tempo de resposta da Celeste estava inflado por ~30 casos):
--   * template enviado no meio da conversa quebra o turno (antes o lead que escreveu dias antes "esperava" até o template);
--   * reação (emoji) do lead não é mensagem esperando resposta; o tempo da Celeste conta da ÚLTIMA mensagem do lead no bloco
--     (ela não responde despedida/"ok"; quando o lead volta a escrever, ela responde em segundos);
--   * envio manual pelo painel (equipe) não é resposta da Celeste.
seq AS (
  SELECT *, LAG(direcao) OVER (PARTITION BY conversa_id ORDER BY recebido_em, msg_id) AS dir_ant
  FROM (
    SELECT * FROM msgs
    UNION ALL
    SELECT m._id, CAST(c.contato AS STRING), c._id, m.direcao, m.recebido_em, m.botao, m.tipo, m.modelo, FALSE, FALSE
    FROM `vertical-theory-489419-a7.ia_atendimento.mensagens` m
    JOIN `vertical-theory-489419-a7.ia_atendimento.conversas` c ON c._id = m._pai_id
    WHERE m.direcao = 'template' AND m.recebido_em >= (SELECT em FROM inicio) AND m.recebido_em <= CURRENT_TIMESTAMP()
      AND NOT COALESCE(c.teste, FALSE) AND CAST(c.contato AS STRING) NOT IN (SELECT contato FROM teste)
  )
),
seq_bloco AS (
  SELECT *, COUNTIF(dir_ant IS NULL OR dir_ant != direcao)
    OVER (PARTITION BY conversa_id ORDER BY recebido_em, msg_id ROWS UNBOUNDED PRECEDING) AS bloco
  FROM seq
),
blocos AS (
  SELECT conversa_id, ANY_VALUE(contato) AS contato, bloco, ANY_VALUE(direcao) AS direcao,
    MIN(recebido_em) AS ini, MAX(recebido_em) AS fim,
    LOGICAL_AND(botao IS NOT NULL) AS so_botao,
    LOGICAL_AND(lembrete) AS so_lembrete,
    LOGICAL_OR(STARTS_WITH(COALESCE(modelo, ''), 'fluxo')) AS automatica,
    MAX(IF(COALESCE(tipo, '') != 'reaction', recebido_em, NULL)) AS fim_sem_reacao,   -- 18/12/2026
    LOGICAL_OR(STARTS_WITH(COALESCE(modelo, ''), 'manual')) AS manual                 -- 18/12/2026
  FROM seq_bloco GROUP BY conversa_id, bloco
),
turnos AS (
  SELECT b1.conversa_id, b1.contato, b1.direcao AS quem_esperava_resposta, b1.ini, b1.fim, b1.so_botao,
    b2.ini AS respondido_em, b2.automatica AS resposta_automatica, b2.so_lembrete AS resposta_e_lembrete, b2.so_botao AS resposta_so_botao,
    IF(b1.direcao = 'lead', TIMESTAMP_DIFF(b2.ini, b1.fim_sem_reacao, SECOND), TIMESTAMP_DIFF(b2.ini, b1.fim, SECOND)) AS segundos,
    b1.fim_sem_reacao
  FROM blocos b1
  JOIN blocos b2 ON b2.conversa_id = b1.conversa_id AND b2.bloco = b1.bloco + 1
  WHERE b1.direcao IN ('lead', 'celeste') AND b2.direcao IN ('lead', 'celeste')            -- 18/12/2026: template no meio = sem turno
    AND NOT (b1.direcao = 'lead' AND (b1.fim_sem_reacao IS NULL OR b2.manual))             -- 18/12/2026: só reação / resposta manual
),
-- leads com quem a Celeste falou sem template antes
celeste_primeira AS (
  SELECT contato, MIN(recebido_em) AS primeira FROM msgs WHERE direcao = 'celeste' GROUP BY contato
),
abertas AS (
  SELECT cp.contato, cp.primeira AS inicio_em,
    (SELECT MIN(e.enviado_em) FROM envios e WHERE e.contato = cp.contato AND e.enviado_em > cp.primeira) AS fim_em
  FROM celeste_primeira cp
  WHERE NOT EXISTS (SELECT 1 FROM envios e WHERE e.contato = cp.contato AND e.enviado_em <= cp.primeira)
),
janelas AS (
  SELECT 'Template' AS origem, contato, codigo, template, enviado_em AS inicio_em,
    COALESCE(proximo_envio_em, TIMESTAMP '2100-01-01') AS fim_em
  FROM envios
  UNION ALL
  SELECT 'Conversa já aberta', contato, 'Conversa já aberta', CAST(NULL AS STRING), inicio_em, COALESCE(fim_em, TIMESTAMP '2100-01-01')
  FROM abertas
),
janela_do_turno AS (
  SELECT t.*, j.origem, j.codigo, j.inicio_em
  FROM turnos t
  JOIN janelas j ON j.contato = t.contato AND t.ini >= j.inicio_em AND t.ini < j.fim_em
  QUALIFY ROW_NUMBER() OVER (PARTITION BY t.conversa_id, t.ini ORDER BY j.inicio_em DESC) = 1
),
clique AS (
  SELECT j.contato, j.inicio_em, MIN(m.recebido_em) AS clique_em
  FROM janelas j JOIN msgs m ON m.contato = j.contato AND m.direcao = 'lead' AND m.botao IS NOT NULL
    AND m.recebido_em >= j.inicio_em AND m.recebido_em < j.fim_em
  GROUP BY 1, 2
),
funil AS (
  SELECT contato, enviado_em, etapa, etapa_ordem FROM `vertical-theory-489419-a7.ia_atendimento.funil_templates` WHERE chamado
)
SELECT
  jt.contato,
  jt.conversa_id,
  jt.origem,
  IF(EXTRACT(HOUR FROM DATETIME(jt.inicio_em, 'America/Sao_Paulo')) BETWEEN 6 AND 15, 'Manhã', 'Noite') AS periodo,
  DATE(jt.inicio_em, 'America/Sao_Paulo') AS data_rodada,
  COALESCE(f.etapa, IF(jt.origem = 'Template', jt.codigo, 'Conversa já aberta')) AS etapa,
  COALESCE(f.etapa_ordem, IF(jt.origem = 'Template', 9, 10)) AS etapa_ordem,
  IF(jt.quem_esperava_resposta = 'lead', 'Celeste', 'Lead') AS quem_respondeu,
  IF(jt.quem_esperava_resposta = 'lead', jt.fim_sem_reacao, jt.fim) AS esperando_desde,
  jt.respondido_em,
  IF(EXTRACT(HOUR FROM DATETIME(IF(jt.quem_esperava_resposta = 'lead', jt.ini, jt.fim), 'America/Sao_Paulo')) BETWEEN 6 AND 15, 'Manhã', 'Noite') AS periodo_do_turno,
  EXTRACT(HOUR FROM DATETIME(IF(jt.quem_esperava_resposta = 'lead', jt.ini, jt.fim), 'America/Sao_Paulo')) AS hora_do_turno,
  jt.segundos,
  ROUND(jt.segundos / 60, 2) AS minutos,
  CASE
    WHEN jt.segundos < 60 THEN '1. Até 1 min'
    WHEN jt.segundos < 300 THEN '2. 1 a 5 min'
    WHEN jt.segundos < 1800 THEN '3. 5 a 30 min'
    WHEN jt.segundos < 7200 THEN '4. 30 min a 2 h'
    WHEN jt.segundos < 86400 THEN '5. 2 h a 24 h'
    ELSE '6. Mais de 24 h'
  END AS faixa,
  jt.quem_esperava_resposta = 'lead' AND jt.so_botao AS lead_so_clicou,
  jt.resposta_automatica AND jt.quem_esperava_resposta = 'lead' AS resposta_automatica,
  jt.quem_esperava_resposta = 'celeste' AND c.clique_em IS NOT NULL AND jt.fim >= c.clique_em AS depois_do_clique,
  -- 10/12/2026 (clínica): resposta do lead que é, na verdade, resposta a um template (clicou num botão, ou chegou um template entre a
  -- última mensagem da Celeste e a do lead). Fica fora do "tempo de resposta do lead durante a conversa".
  jt.quem_esperava_resposta = 'celeste' AND (jt.resposta_so_botao OR EXISTS (
    SELECT 1 FROM envios e WHERE e.contato = jt.contato AND e.enviado_em > jt.fim AND e.enviado_em <= jt.respondido_em)) AS resposta_ao_template,
  CURRENT_TIMESTAMP() AS calculado_em
FROM janela_do_turno jt
LEFT JOIN funil f ON jt.origem = 'Template' AND f.contato = jt.contato AND f.enviado_em = jt.inicio_em
LEFT JOIN clique c ON c.contato = jt.contato AND c.inicio_em = jt.inicio_em
WHERE NOT (jt.quem_esperava_resposta = 'lead' AND jt.resposta_e_lembrete)
