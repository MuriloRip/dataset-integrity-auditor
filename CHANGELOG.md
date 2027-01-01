# Changelog

Todas as mudanças relevantes deste projeto serão registradas aqui.
O formato segue, de forma simplificada, o Keep a Changelog e o versionamento semântico.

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
