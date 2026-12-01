-- Mensagem ao prestador com várias glosas: cada entrada de textos_prestadores ganha a versão curta.
--   desvio_curto     frase do problema (vai como item da mensagem)
--   orientacao_curta o que o prestador precisa saber, quando o desvio não se explica sozinho (opcional)
-- Sem elas, a mensagem usa o fim do título da entrada. Rodar ANTES de publicar a versão do app que as grava.
ALTER TABLE textos_prestadores
  ADD COLUMN IF NOT EXISTS desvio_curto text,
  ADD COLUMN IF NOT EXISTS orientacao_curta text;
