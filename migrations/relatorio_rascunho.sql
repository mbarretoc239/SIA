-- Rascunho do relatório de auditoria, um por usuário, cifrado com Fernet pelo app (traz imagens de
-- pacientes). RLS ligado e sem policy nenhuma de propósito: só o service_role, no servidor, alcança.
create table if not exists public.relatorio_rascunho (
    usuario_id text primary key,
    payload_cifrado text not null,
    atualizado_em timestamptz not null default now()
);
create table if not exists public.relatorio_rascunho_imagem (
    usuario_id text not null references public.relatorio_rascunho (usuario_id) on delete cascade,
    imagem_id text not null,
    payload_cifrado text not null,
    primary key (usuario_id, imagem_id)
);
alter table public.relatorio_rascunho enable row level security;
alter table public.relatorio_rascunho_imagem enable row level security;
