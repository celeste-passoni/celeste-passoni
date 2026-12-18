-- vw_eficiencia_rodadas (10/12/2026, pedido da clínica): eficiência da Celeste por RODADA (Manhã × Noite), desde 08/12/2026
-- (início das rodadas das 11h e das 20h no número oficial). Página "Eficiência por rodada" do Power BI do funil.
-- Grão: 1 linha por template enviado (origem 'Template') + 1 linha por lead com quem a Celeste falou SEM template antes
-- (origem 'Conversa já aberta': indicação, lead que escreveu sozinho, conversa assumida da recepção).
-- Período: hora do envio do template ou, sem template, da 1ª mensagem da Celeste ao lead no período. Manhã = 6h–15h59;
-- Noite = 16h–5h59 (as rodadas são às 11h e às 20h; madrugada conta como noite).
-- No Power BI, toda métrica é CONTAGEM DISTINTA de `contato` com o filtro da coluna. Dentro de uma rodada o lead aparece uma vez só.
-- Funil (cada etapa dentro da janela do envio: do template até o próximo template ao mesmo lead):
--   chamado → respondeu (clicou num botão ou escreveu) → continuou (escreveu mensagem, não só clicou, e não pediu para sair)
--   → recebeu_formulario (a Celeste pediu nome completo e CPF para reservar; mensagens.pede_cadastro, calculado no espelho)
--   respondeu = conversa ativa (status "Em conversa") + finalizada (motivo = status atual da conversa: opt-out, Irá nos retornar, Agendado...)
--   → agendou (mesma atribuição do funil: último template recebido antes da marcação; vem de funil_templates).
-- Tempos: minutos até a 1ª resposta; minutos do lead para ESCREVER depois do clique (o clique não conta; contado a partir da
-- última mensagem da Celeste depois do clique); tempo de resposta da Celeste (a partir da 1ª mensagem do lead não respondida,
-- sem os lembretes). Os tempos turno a turno estão em vw_eficiencia_tempos.
-- 12/12/2026 (clínica: "a contagem tem que ser por consultas e não leads"): cada consulta A MAIS marcada no mesmo WhatsApp
-- (linha 'Consulta adicional' do funil_templates) vira uma linha extra aqui: cópia da linha em que o lead agendou (ou, sem ela,
-- da linha mais recente do lead), com agendou = TRUE e a data de marcação/consulta daquela consulta, e os tempos em branco.
-- Contato, rodada e demais colunas são os da linha copiada, então nenhuma contagem distinta de leads muda. No Power BI,
-- "Agendaram" = CONTAGEM DE LINHAS com agendou = TRUE (não mais contagem distinta de contato).
-- Gerada pelo espelho (celeste.jobs.espelho), DEPOIS de funil_templates; a fonte é este arquivo no repositório.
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
conversa_atual AS (   -- 10/12/2026 (clínica): situação ATUAL da conversa do lead (a mais recente), para dividir quem respondeu em ativa × finalizada
  SELECT CAST(contato AS STRING) AS contato, status
  FROM `vertical-theory-489419-a7.ia_atendimento.conversas`
  WHERE NOT COALESCE(teste, FALSE)
  QUALIFY ROW_NUMBER() OVER (PARTITION BY CAST(contato AS STRING)
                             ORDER BY COALESCE(ultima_msg_lead_em, ultima_msg_celeste_em, criado_em) DESC) = 1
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
    b2.ini AS respondido_em, b2.automatica AS resposta_automatica, b2.so_lembrete AS resposta_e_lembrete,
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
na_janela AS (
  SELECT j.origem, j.contato, j.inicio_em,
    MIN(IF(m.direcao = 'lead', m.recebido_em, NULL)) AS primeira_resposta_em,
    MIN(IF(m.direcao = 'lead' AND m.botao IS NOT NULL, m.recebido_em, NULL)) AS clique_em,
    MIN(IF(m.direcao = 'lead' AND m.botao IS NULL AND m.tipo IN ('text', 'audio', 'image', 'document', 'video'), m.recebido_em, NULL)) AS escreveu_em,
    LOGICAL_OR(m.direcao = 'celeste' AND m.pede_cadastro) AS pediu_cadastro,
    MIN(IF(m.direcao = 'celeste' AND m.pede_cadastro, m.recebido_em, NULL)) AS formulario_em,
    COUNTIF(m.direcao = 'lead') AS mensagens_do_lead,
    COUNTIF(m.direcao = 'celeste') AS mensagens_da_celeste
  FROM janelas j
  LEFT JOIN msgs m ON m.contato = j.contato AND m.recebido_em >= j.inicio_em AND m.recebido_em < j.fim_em
  GROUP BY 1, 2, 3
),
celeste_antes_da_escrita AS (   -- última mensagem da Celeste entre o clique e a 1ª mensagem escrita (a partir dela conta o tempo do lead)
  SELECT nj.contato, nj.inicio_em, MAX(m.recebido_em) AS em
  FROM na_janela nj
  JOIN msgs m ON m.contato = nj.contato AND m.direcao = 'celeste' AND m.recebido_em >= nj.clique_em AND m.recebido_em < nj.escreveu_em
  WHERE nj.clique_em IS NOT NULL AND nj.escreveu_em > nj.clique_em
  GROUP BY 1, 2
),
tempo_celeste AS (   -- tempo de resposta da Celeste em cada janela (sem lembretes)
  SELECT j.contato, j.inicio_em,
    APPROX_QUANTILES(t.segundos, 2)[OFFSET(1)] AS mediana_s, MAX(t.segundos) AS max_s, COUNT(*) AS respostas
  FROM janelas j
  JOIN turnos t ON t.contato = j.contato AND t.ini >= j.inicio_em AND t.ini < j.fim_em
  WHERE t.quem_esperava_resposta = 'lead' AND NOT t.resposta_e_lembrete
  GROUP BY 1, 2
),
funil AS (
  SELECT contato, enviado_em, entregue, lido, respondeu, primeira_resposta_em, botao_clicado, marcou, data_marcacao, data_consulta,
    etapa, etapa_ordem, rotulo_versao
  FROM `vertical-theory-489419-a7.ia_atendimento.funil_templates`
  WHERE chamado
),
marc_sem_template AS (   -- marcação da Celeste no período que o funil não atribuiu a um template do período
  SELECT contato, MIN(data_marcacao) AS data_marcacao, MIN(data_consulta) AS data_consulta
  FROM `vertical-theory-489419-a7.ia_atendimento.funil_templates`
  WHERE marcou AND data_marcacao >= DATE '2026-12-08' AND codigo_fluxo IS DISTINCT FROM 'Consulta adicional'
    AND (chamado OR codigo_fluxo IN ('Sem template', 'Lead novo'))   -- 14/12: a consulta movida para a T1 volta pelo envio dela (marc_movida)
    AND contato NOT IN (SELECT f.contato FROM funil f WHERE f.marcou AND f.enviado_em >= (SELECT em FROM inicio))
  GROUP BY contato
),
consultas_extras AS (   -- 12/12/2026: consultas a mais do mesmo contato (ver cabeçalho)
  SELECT contato, data_marcacao, data_consulta, ROW_NUMBER() OVER (PARTITION BY contato ORDER BY data_marcacao, data_consulta) AS n
  FROM `vertical-theory-489419-a7.ia_atendimento.funil_templates`
  WHERE codigo_fluxo = 'Consulta adicional' AND data_marcacao >= DATE '2026-12-08'
),
marc_movida AS (   -- 14/12/2026: o funil passou a pôr na coluna T1 a consulta marcada depois de um template de fora da esteira
  -- (retorno combinado, recontato, retomada): linha sem envio, com o codigo_fluxo do template. Aqui ela volta para o envio que a gerou.
  SELECT m.contato, m.data_marcacao, m.data_consulta, f.enviado_em
  FROM `vertical-theory-489419-a7.ia_atendimento.funil_templates` m
  JOIN `vertical-theory-489419-a7.ia_atendimento.funil_templates` f
    ON f.contato = m.contato AND f.chamado AND f.codigo_fluxo = m.codigo_fluxo AND f.data_envio <= m.data_marcacao
  WHERE m.marcou AND NOT m.chamado AND m.data_marcacao >= DATE '2026-12-08'
    AND m.codigo_fluxo NOT IN ('Sem template', 'Lead novo', 'Consulta adicional')
  QUALIFY ROW_NUMBER() OVER (PARTITION BY m.contato ORDER BY f.enviado_em DESC) = 1
),
linhas AS (
  SELECT j.origem, j.contato, j.codigo, j.template, j.inicio_em,
    COALESCE(f.etapa, IF(j.origem = 'Template', j.codigo, 'Conversa já aberta')) AS etapa,
    COALESCE(f.etapa_ordem, IF(j.origem = 'Template', 9, 10)) AS etapa_ordem,
    f.rotulo_versao,
    f.entregue, f.lido,
    IF(j.origem = 'Template', COALESCE(f.respondeu, FALSE), nj.primeira_resposta_em IS NOT NULL) AS respondeu,
    IF(j.origem = 'Template', f.primeira_resposta_em, nj.primeira_resposta_em) AS primeira_resposta_em,
    IF(j.origem = 'Template', f.botao_clicado, NULL) AS botao_clicado,
    IF(j.origem = 'Template', COALESCE(f.marcou, FALSE) OR mm.contato IS NOT NULL, ms.contato IS NOT NULL) AS agendou,
    COALESCE(f.data_marcacao, mm.data_marcacao, ms.data_marcacao) AS data_marcacao,
    COALESCE(f.data_consulta, mm.data_consulta, ms.data_consulta) AS data_consulta,
    nj.clique_em, nj.escreveu_em, nj.pediu_cadastro, nj.formulario_em, nj.mensagens_do_lead, nj.mensagens_da_celeste,
    cae.em AS celeste_antes_da_escrita_em,
    tc.mediana_s, tc.max_s, tc.respostas
  FROM janelas j
  LEFT JOIN funil f ON j.origem = 'Template' AND f.contato = j.contato AND f.enviado_em = j.inicio_em
  LEFT JOIN marc_sem_template ms ON j.origem = 'Conversa já aberta' AND ms.contato = j.contato
  LEFT JOIN marc_movida mm ON j.origem = 'Template' AND mm.contato = j.contato AND mm.enviado_em = j.inicio_em
  LEFT JOIN na_janela nj ON nj.origem = j.origem AND nj.contato = j.contato AND nj.inicio_em = j.inicio_em
  LEFT JOIN celeste_antes_da_escrita cae ON cae.contato = j.contato AND cae.inicio_em = j.inicio_em
  LEFT JOIN tempo_celeste tc ON tc.contato = j.contato AND tc.inicio_em = j.inicio_em
),
saida AS (
SELECT
  l.contato,
  l.origem,
  IF(EXTRACT(HOUR FROM DATETIME(l.inicio_em, 'America/Sao_Paulo')) BETWEEN 6 AND 15, 'Manhã', 'Noite') AS periodo,
  DATE(l.inicio_em, 'America/Sao_Paulo') AS data,
  EXTRACT(HOUR FROM DATETIME(l.inicio_em, 'America/Sao_Paulo')) AS hora,
  l.inicio_em AS enviado_em,
  l.etapa,
  l.etapa_ordem,
  l.codigo AS codigo_fluxo,
  l.template,
  l.rotulo_versao,
  -- funil
  TRUE AS chamado,
  COALESCE(l.entregue, FALSE) AS entregue,
  COALESCE(l.lido, FALSE) AS lido,
  l.respondeu,
  l.botao_clicado IS NOT NULL AS clicou,
  l.botao_clicado,
  l.escreveu_em IS NOT NULL AND l.contato NOT IN (SELECT contato FROM optout) AS continuou,
  COALESCE(l.pediu_cadastro, FALSE) AS recebeu_formulario,
  l.agendou,
  l.contato IN (SELECT contato FROM optout) AS pediu_para_sair,
  -- 10/12/2026 (clínica): quem respondeu = conversa ativa ("Em conversa") + conversa finalizada (qualquer outro status, que é o motivo)
  -- 10/12/2026 (clínica): agendamento é SEMPRE o do TI Saúde (`agendou`, mesma fonte do funil), não o status da conversa. Quem
  -- marcou no TI Saúde conta como finalizada com motivo "Agendado", qualquer que seja o status; status "Agendado" sem marcação
  -- no TI Saúde aparece separado, para conferir.
  CASE WHEN NOT l.respondeu THEN NULL WHEN l.agendou THEN 'Finalizada' WHEN ca.status = 'Em conversa' THEN 'Ativa' ELSE 'Finalizada' END AS situacao_conversa,
  CASE
    WHEN NOT l.respondeu THEN NULL
    WHEN l.agendou THEN 'Agendado'
    WHEN ca.status = 'Em conversa' THEN NULL
    WHEN ca.status = 'Agendado' THEN 'Agendado na conversa, sem marcação no TI Saúde'
    ELSE COALESCE(ca.status, 'Sem conversa registrada')
  END AS motivo_finalizacao,
  l.data_marcacao,
  l.data_consulta,
  -- tempos (minutos)
  ROUND(TIMESTAMP_DIFF(l.primeira_resposta_em, l.inicio_em, SECOND) / 60, 1) AS min_ate_resposta,
  ROUND(TIMESTAMP_DIFF(l.escreveu_em, COALESCE(l.celeste_antes_da_escrita_em, l.clique_em), SECOND) / 60, 1) AS min_lead_escreve_apos_clique,
  CASE
    WHEN l.botao_clicado IS NULL THEN NULL
    WHEN l.escreveu_em IS NULL OR l.escreveu_em < l.clique_em THEN '6. Não escreveu'
    WHEN TIMESTAMP_DIFF(l.escreveu_em, COALESCE(l.celeste_antes_da_escrita_em, l.clique_em), SECOND) < 300 THEN '1. Até 5 min'
    WHEN TIMESTAMP_DIFF(l.escreveu_em, COALESCE(l.celeste_antes_da_escrita_em, l.clique_em), SECOND) < 1800 THEN '2. 5 a 30 min'
    WHEN TIMESTAMP_DIFF(l.escreveu_em, COALESCE(l.celeste_antes_da_escrita_em, l.clique_em), SECOND) < 7200 THEN '3. 30 min a 2 h'
    WHEN TIMESTAMP_DIFF(l.escreveu_em, COALESCE(l.celeste_antes_da_escrita_em, l.clique_em), SECOND) < 86400 THEN '4. 2 h a 24 h'
    ELSE '5. Mais de 24 h'
  END AS faixa_lead_apos_clique,
  ROUND(l.mediana_s / 60, 2) AS min_resposta_celeste_mediana,
  ROUND(l.max_s / 60, 2) AS min_resposta_celeste_max,
  l.respostas AS respostas_da_celeste,
  l.mensagens_do_lead,
  l.mensagens_da_celeste,
  CURRENT_TIMESTAMP() AS calculado_em
FROM linhas l
LEFT JOIN conversa_atual ca ON ca.contato = l.contato
)
SELECT * FROM saida
UNION ALL
-- 12/12/2026: consulta a mais do mesmo contato (ver cabeçalho)
SELECT s.* REPLACE (
    TRUE AS agendou, x.data_marcacao AS data_marcacao, x.data_consulta AS data_consulta,
    IF(FALSE, s.min_ate_resposta, NULL) AS min_ate_resposta,
    IF(FALSE, s.min_lead_escreve_apos_clique, NULL) AS min_lead_escreve_apos_clique,
    IF(FALSE, s.min_resposta_celeste_mediana, NULL) AS min_resposta_celeste_mediana,
    IF(FALSE, s.min_resposta_celeste_max, NULL) AS min_resposta_celeste_max,
    IF(FALSE, s.respostas_da_celeste, NULL) AS respostas_da_celeste,
    IF(FALSE, s.mensagens_do_lead, NULL) AS mensagens_do_lead,
    IF(FALSE, s.mensagens_da_celeste, NULL) AS mensagens_da_celeste)
FROM consultas_extras x
JOIN saida s ON s.contato = x.contato
QUALIFY ROW_NUMBER() OVER (PARTITION BY x.contato, x.n ORDER BY s.agendou DESC, s.enviado_em DESC) = 1
