-- Modelo (.pptx) do relatório de auditoria. Uma linha só, cifrada com Fernet pelo app: o modelo traz
-- dados dos responsáveis técnicos e o repositório é público. Sem policy de delete de propósito.
create table if not exists public.relatorio_modelo (
    id smallint primary key default 1 check (id = 1),
    payload_cifrado text not null,
    importado_por text,
    importado_em timestamptz not null default now()
);
alter table public.relatorio_modelo enable row level security;
create policy "Permitir leitura anon" on public.relatorio_modelo for select using (true);
create policy "Permitir insercao anon" on public.relatorio_modelo for insert with check (true);
create policy "Permitir atualizacao anon" on public.relatorio_modelo for update using (true) with check (true);
