# CAFÉ COM CONSELHEIRO

Painel na Vercel, ligado à CRN. Mostra, por etiqueta `CAFE-` do Pipedrive: leads, custo, vendas, receita (bruta e com multiplicador), ROI, abertos por funil/etapa, perdidos por motivo e lista de leads.

## Subir na Vercel
1. Suba esta pasta num repositório do GitHub e importe na Vercel (Framework: Other).
2. Em **Settings → Environment Variables**, crie:
   - `PIPEDRIVE_TOKEN`: seu token do Pipedrive
   - `CRN_GITHUB_TOKEN`: token fine-grained do GitHub, só para o repositório CRN, Contents: Read-only
3. Faça o deploy.
4. Atualização automática quando uma regra da CRN mudar: crie um **Deploy Hook** (Settings → Git → Deploy Hooks, na Production Branch). Mande o link para o Rodrigo, que cadastra nos Secrets da CRN como `HOOK_CAFE_COM_CONSELHEIRO`, e peça para ele registrar o painel no `paineis.json`.

Token nunca vai no código nem no repositório.

## Rotas
- `/` → painel
- `/api/dados` → dados (cache de 10 min; `?forcar=1` ignora o cache, igual ao botão "Atualizar painel")
- `/crn-versao` → `{"versao": "..."}` (público, sem dado)

## Regras deste painel (não estão na CRN)
- Lead do Café = negócio com etiqueta que começa com `CAFE-`. Etiqueta nova com esse prefixo entra sozinha.
- Data do Café = data no nome da etiqueta (`CAFE-DDMMAA`). Sufixo como `-V2` fica na mesma data.
- Busca = negócios alterados desde 7 dias antes do Café mais antigo, só os que têm etiqueta `CAFE-`.
- Custo = R$ 0,62 por lead por etiqueta: lead com duas etiquetas conta duas vezes.
- Venda do Café = ganho com data de ganho ≥ data do Café. Ganho anterior não entra.
- ROI = (receita − custo) ÷ custo, com 2 casas, sem "%", no bruto e com multiplicador. No total, cada venda conta uma vez só.

Regras oficiais da CRN usadas: R0, R3, R4, G1, M8, M9, M2.
