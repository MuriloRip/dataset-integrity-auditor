# Changelog

Todas as mudanças relevantes deste projeto serão registradas aqui.
O formato segue, de forma simplificada, o Keep a Changelog e o versionamento semântico.

## [5.0.0] - 2027-01-01

### Adicionado

- Importação de exportações comuns como manifesto: JSONL, COCO JSON, Label Studio JSON e CVAT XML, além de CSV/JSON. Split só é inferido de campo explícito ou segmento inequívoco do caminho; imagem com mais de um rótulo e caminho remoto são recusados com erro claro. O relatório registra o formato detectado em `input.format`. Exportação separada por split pode declarar o split com `--manifest-split`, com conflito recusado.
- Alerta configurável de imagem possivelmente borrada (`blurry_image`), por energia média do gradiente em miniatura. Limiar em `--blur-threshold`/`blur_threshold`, regra `blur` desligável, `sharpness_score` no inventário e contagem/mediana por classe.
- Subcomando `compare` para comparar dois relatórios JSON ou baselines: achados novos, resolvidos e que continuam pelo fingerprint, diferença de métricas do resumo e saída em texto, JSON, HTML ou CSV. `--fail-on-added` controla o código de saída.
- Limite de pares duplicados listados no relatório: `--max-duplicate-pairs`/`max_reported_duplicate_pairs`, padrão 10000, com amostragem determinística espalhada e contadores de total/listados/truncado no resumo. Grupos, clusters e achados continuam usando todos os pares; `0` lista todos.
- Dataset sintético ganhou imagem borrada e manifestos JSONL/COCO equivalentes; relatórios de comparação de demonstração versionados.

### Alterado

- Schema do relatório JSON atualizado para `5.0`, mantendo os campos principais anteriores e adicionando formato de entrada, nitidez e contadores de amostragem de pares.

## [4.0.0] - 2027-01-01

### Adicionado

- Manifesto de splits em CSV ou JSON como alternativa às pastas `train/val/test`: caminho principal apontando para o manifesto ou `--manifest`. Caminhos relativos à pasta do manifesto, aliases de cabeçalho e split, erro para imagem repetida ou em dois splits/classes e achado crítico `missing_file` para arquivo listado ausente.
- Alertas configuráveis de qualidade: imagem quase em branco (`near_blank_image`), quase sólida (`near_solid_image`) e resolução extrema (`extreme_resolution`), com limiares na CLI e na configuração e regras `image_quality`/`resolution` desligáveis. Transparência é composta sobre branco antes da medição.
- Relatório de qualidade por classe em `class_quality` no JSON e seção própria no HTML: contagens por split, faixa/mediana de tamanho, proporção, brilho médio e imagens em cada alerta, duplicata e vazamento.
- Dataset sintético ganhou imagem em branco, miniatura, faixa extrema e `manifest.csv` equivalente; CI roda também pelo manifesto.

### Alterado

- Schema do relatório JSON atualizado para `4.0`, mantendo os campos principais anteriores e adicionando `input`, `class_quality` e métricas de brilho no inventário.

## [3.0.0] - 2027-01-01

### Adicionado

- Orientação EXIF aplicada antes das dimensões e do dHash: foto girada só no metadado compara igual à mesma foto em pé. O inventário registra `exif_orientation` e `orientation_applied`.
- Clusters de duplicatas visuais legíveis no JSON e no HTML, com representante (medoide), membros por split/classe, número de pares e distâncias mínima/máxima/média. `visual_duplicate_groups` continua existindo.
- Relatório SARIF 2.1.0 opcional com `--sarif`, para code scanning, com regra por tipo de achado e fingerprint estável.
- Checagem opcional de proporção dos splits: `expected_split_proportions` e `split_proportion_tolerance` na configuração, ou `--expected-splits train=0.7,val=0.15,test=0.15` e `--split-tolerance` na CLI. A proporção usa imagens válidas e a regra pode ser desligada com `rules.split_proportions = false`.

### Alterado

- Schema do relatório JSON atualizado para `3.0`, mantendo os campos principais das versões anteriores.
- Achados de duplicata/vazamento visual passam a trazer `cluster_id`, representante, pares e distância máxima nos detalhes.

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
