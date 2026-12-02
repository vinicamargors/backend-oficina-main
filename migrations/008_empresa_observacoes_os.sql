-- Observações fixas da oficina impressas nas Ordens de Serviço (ex.: regra de garantia para peças do cliente)
ALTER TABLE public.empresas
  ADD COLUMN IF NOT EXISTS observacoes_os text DEFAULT NULL;
