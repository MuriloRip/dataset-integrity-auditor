# Changelog

Todas as mudanças relevantes deste projeto serão registradas aqui.
O formato segue, de forma simplificada, o Keep a Changelog e o versionamento semântico.

## [2.0.0] - 2027-01-01

### Adicionado

- Arquivo de configuração opcional em TOML ou JSON, com validação e precedência CLI > configuração > padrão.
- Regras ligáveis/desligáveis para corrupção, duplicatas, vazamento, classe ausente e desbalanceamento.
- Baseline de achados conhecidos: `--write-baseline` grava, `--baseline` reprova só achado novo e mantém o conhecido visível no relatório.
- Relatório CSV opcional com uma linha por achado.
- `--fail-on` para reprovar por qualquer achado, só crítico, só alerta ou nenhum.
- `--jobs` para inspecionar imagens com threads, mantendo ordem determinística.
- Índice por bandas para candidatos de duplicata visual com limiar até 10, sem varrer todos os pares de hashes únicos.
- Fingerprint estável por achado e contadores de conhecidos/novos/resolvidos no relatório.

### Alterado

- Schema do relatório JSON atualizado para `2.0`, mantendo os campos principais da v1.
- Comandos e relatórios da v1 continuam funcionando; CSV, configuração e baseline são opcionais.

## [1.0.0] - 2027-01-01

### Adicionado

- CLI local para auditar datasets de classificação de imagens organizados em `train/`, `val/` ou `validation/` e `test/`.
- Detecção de imagens corrompidas ou ilegíveis.
- Detecção de duplicatas exatas por SHA-256.
- Detecção de duplicatas visuais por dHash com limiar configurável.
- Detecção de vazamento exato e visual entre splits diferentes.
- Contagens por split e classe, com alerta de desbalanceamento e classe ausente.
- Relatórios JSON estruturado e HTML autocontido.
- Códigos de saída para CI: `0` sem achados, `1` com achados e `2` erro de uso ou entrada.
- Dataset sintético reproduzível e relatórios de demonstração.
- Testes automatizados e workflow de CI.
