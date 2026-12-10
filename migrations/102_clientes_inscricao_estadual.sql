-- Adiciona inscrição estadual do destinatário na tabela clientes (exigida na NF-e para PJ contribuinte de ICMS, indIeDest = 1)
ALTER TABLE public.clientes
  ADD COLUMN IF NOT EXISTS inscricao_estadual text;
