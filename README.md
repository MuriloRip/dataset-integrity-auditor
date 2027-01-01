# Dataset Integrity Auditor

Auditor local de integridade para datasets de classificação de imagens.

Um dataset pode parecer pronto e ainda assim produzir uma métrica falsa: a mesma imagem aparece no treino e no teste, uma foto quase idêntica vaza entre splits, arquivos corrompidos quebram o pipeline e uma classe domina as outras. O **Dataset Integrity Auditor** encontra esses problemas antes do treino, sem enviar imagens para a nuvem e sem tentar corrigir o dataset automaticamente.

![Relatório HTML gerado a partir do dataset sintético, com 18 imagens, 1 corrompida, vazamentos exato e visual, tabela de splits e achados críticos](docs/assets/relatorio-html.png)

![Diagrama do fluxo: dataset em pastas ou manifesto passa pela auditoria com SHA-256, dHash, hash robusto, EXIF, qualidade, borrão e contagem de splits, e gera relatórios HTML, JSON, CSV e SARIF](docs/assets/fluxo-auditoria.png)

## Para quem é

Para quem treina ou avalia modelo de classificação de imagem e organiza os dados assim:

```text
dataset/
  train/
    gatos/
    cachorros/
  val/
    gatos/
    cachorros/
  test/
    gatos/
    cachorros/
```

Aliases aceitos: `training/` para `train/`, `validation/` ou `valid/` para `val/` e `testing/` para `test/`. Não use dois diretórios para o mesmo split. Basta um split para rodar, mas vazamento entre splits só pode ser detectado quando há pelo menos dois.

A primeira pasta dentro do split é o nome da classe; subpastas mais profundas continuam pertencendo a essa classe. Imagem solta direto no split entra como `(sem classe)`.

### Ou por manifesto

Se as imagens não estão em pastas de split, liste cada uma num CSV ou JSON com caminho, split e classe. Os caminhos são relativos à pasta do manifesto:

```csv
path,split,class
imgs/gato-01.png,train,gatos
imgs/gato-02.png,test,gatos
imgs/cao-01.png,validation,cachorros
```

```bash
dataset-integrity-auditor ./splits.csv
# equivalente: dataset-integrity-auditor ./dataset --manifest ./splits.csv
```

No JSON, use uma lista de objetos `{"path": ..., "split": ..., "class": ...}` ou um objeto com essa lista em `images`. CSV aceita vírgula, ponto e vírgula ou tabulação, e os cabeçalhos também podem ser `arquivo`, `conjunto` e `classe`. A mesma imagem listada duas vezes — ou em dois splits/classes — é erro de entrada; arquivo listado que não existe vira achado crítico `missing_file`.

Também importa exportações comuns, sem adivinhar o que a exportação não diz:

- **JSONL** (`.jsonl`): um objeto por linha, incluindo `{"image": {"path": ...}, "subset": ..., "label": ...}`.
- **COCO** (`.json` com `images`, `annotations` e `categories`): a categoria vira classe. O split precisa vir em `split`/`subset` da imagem ou num segmento inequívoco do caminho, como `train/gatos/a.png`.
- **Label Studio** (`.json`): lê `data.image`, `data.split` opcional e o rótulo de `choices`/`labels`.
- **CVAT** (`.xml`): lê `<image name="..." subset="...">` e o `label` de `tag`/`box`.

Imagem com mais de um rótulo é recusada, porque este auditor é de classificação com um rótulo por imagem. Caminho remoto `http(s)` também é recusado: baixe as imagens e aponte para os arquivos locais. Caminho absoluto, com `..`, por link simbólico ou para fora da pasta do manifesto também é recusado por padrão; se o dataset é seu e você quer permitir, use `--allow-external-manifest-paths`. Nesse caso o relatório usa nome estável `@external/<resumo>/<arquivo>`, sem expor o caminho absoluto e sem colidir externas com o mesmo nome. Se o split não estiver na exportação nem no caminho, a ferramenta para e diz isso, em vez de inventar um split. Para exportação separada por split, informe explicitamente com `--manifest-split train` (ou `val`/`test`); se isso conflitar com o split da exportação ou do caminho, é erro de entrada.

## O que ele verifica

- Imagens corrompidas ou ilegíveis.
- Duplicatas exatas por SHA-256.
- Duplicatas visuais prováveis por dHash, com limiar configurável e orientação EXIF aplicada antes do hash.
- Cópia recortada ou girada gravada nos pixels, por hash robusto multivista conservador, desligável com `--no-robust-hash`.
- Vazamento exato ou visual entre splits diferentes.
- Contagem de imagens por split e por classe.
- Desbalanceamento por classe e classe ausente em split.
- Proporção dos splits fora do esperado, quando configurada.
- Imagem quase em branco ou quase sólida, sem variação útil de brilho.
- Imagem possivelmente borrada, por energia de gradiente abaixo do limiar configurável.
- Resolução extrema: lado abaixo do mínimo, acima do máximo ou proporção largura/altura exagerada.
- Qualidade resumida por classe: contagens por split, faixa de tamanho, brilho médio e quantas imagens caíram em cada alerta.
- Clusters de duplicatas visuais com representante, contagem por método e distâncias, calculados sem materializar todos os pares quando a lista do relatório é limitada.
- Relatório JSON estruturado para automação.
- Relatório HTML autocontido para leitura humana.
- CSV opcional, uma linha por achado.
- SARIF 2.1.0 opcional, para code scanning.
- Configuração opcional em TOML ou JSON.
- Baseline de achados conhecidos para CI falhar só no que é novo.
- Comparação entre dois relatórios/baselines: achado novo, resolvido e que continua.
- Lista de pares duplicados limitada por amostragem espalhada, para relatório de dataset grande não explodir.
- Código de saída pronto para CI.

## Instalação

Requer Python 3.10 ou superior. Depois de clonar o repositório:

```bash
python -m pip install .
dataset-integrity-auditor --version
```

Para desenvolvimento, sem instalar no ambiente global:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

## Uso

```bash
dataset-integrity-auditor ./dataset \
  --json dataset-audit.json \
  --html dataset-audit.html
```

Também funciona como módulo:

```bash
python -m dataset_integrity_auditor ./dataset
```

Opções principais:

```bash
dataset-integrity-auditor ./dataset --phash-threshold 5 --imbalance-ratio 3.0
```

- `--phash-threshold`: distância máxima de Hamming do dHash para considerar duplicata visual. Padrão: `5`. Menor é mais conservador; maior encontra mais parecidas e pode gerar falso positivo.
- `--imbalance-ratio`: razão entre a maior e a menor classe; gera alerta quando a razão atinge ou passa esse valor. Padrão: `3.0`.
- `--csv caminho`: também grava CSV com uma linha por achado.
- `--sarif caminho`: também grava SARIF 2.1.0, para subir no code scanning do GitHub ou ferramenta equivalente.
- `--expected-splits train=0.7,val=0.15,test=0.15`: proporção esperada de imagens válidas por split. Precisa somar 1. Sem isso, a proporção não é checada.
- `--split-tolerance 0.05`: tolerância da proporção em fração; `0.05` são 5 pontos percentuais. Padrão: `0.05`.
- `--config caminho`: lê limiares e regras de um arquivo TOML ou JSON.
- `--baseline caminho`: usa um baseline de achados conhecidos.
- `--write-baseline caminho`: grava os achados atuais como baseline e sai com código `0`.
- `--fail-on any|critical|warning|none`: define quais achados novos geram código `1`. Padrão: `any`.
- `--jobs N`: inspeciona imagens com N threads, de 1 a 32. O resultado mantém a mesma ordem.
- `--manifest caminho`: lê os splits de um manifesto/exportação em vez das pastas.
- `--manifest-split train|val|test`: split explícito para exportação separada que não traz split próprio.
- `--blank-white-ratio 0.98`: fração de pixels quase brancos que gera alerta de imagem em branco.
- `--solid-stddev 2.0`: desvio de brilho máximo para alerta de imagem quase sólida.
- `--min-dimension 32` e `--max-dimension 8192`: menor e maior lado aceitos, em pixels.
- `--max-aspect-ratio 10`: proporção largura/altura máxima aceita.
- `--blur-threshold 10`: nitidez mínima antes do alerta `blurry_image`. Menor deixa passar mais; `0` desliga na prática.
- `--max-duplicate-pairs 10000`: máximo de pares visuais listados em `visual_duplicate_pairs`, amostrados de forma espalhada e determinística. `0` lista todos. Grupos, clusters e achados usam a contagem completa por multiplicidade, sem montar a lista inteira de pares só para resumir.
- `--robust-hash` / `--no-robust-hash`: liga ou desliga o hash visual adicional para recorte/rotação. Padrão: ligado.
- `--robust-hash-threshold 2`: distância máxima do hash robusto, de 0 a 16. O padrão é conservador; subir aumenta falso positivo.
- `--allow-external-manifest-paths`: permite manifesto apontando para caminho absoluto, `..`, link simbólico ou fora da pasta do manifesto. Sem isso, é erro de entrada.
- `--no-json` e `--no-html`: desliga a geração de um dos relatórios.
- `--version`: mostra a versão instalada.

### Configuração

Exemplo em `examples/dataset-audit.toml`:

```toml
phash_threshold = 5
imbalance_ratio = 3.0
fail_on = "any"
jobs = 4
split_proportion_tolerance = 0.05
blank_white_ratio = 0.98
solid_stddev = 2.0
min_image_dimension = 32
max_image_dimension = 8192
max_aspect_ratio = 10.0
blur_threshold = 10.0
max_reported_duplicate_pairs = 10000
robust_visual_hash = true
robust_hash_threshold = 2
allow_external_manifest_paths = false

[expected_split_proportions]
train = 0.7
val = 0.15
test = 0.15

[rules]
corrupt_images = true
exact_duplicates = true
visual_duplicates = true
leakage = true
missing_classes = true
class_imbalance = true
split_proportions = true
image_quality = true
blur = true
resolution = true
```

Uso:

```bash
dataset-integrity-auditor ./dataset --config dataset-audit.toml
```

A precedência é simples: **CLI > arquivo de configuração > padrão**. A proporção de cada split é calculada sobre as imagens válidas; split esperado que não existe conta como 0% e gera alerta se passar da tolerância. Chave desconhecida, tipo errado, limiar fora da faixa e regra desconhecida são erro de entrada, código `2`. Desligar uma regra tira aquele tipo de achado do relatório e do código de saída; as contagens estruturais continuam no JSON.

### Baseline para CI

Dataset antigo costuma ter problema conhecido que ninguém vai corrigir hoje. O baseline registra esses achados para o CI reprovar só quando aparece problema novo:

```bash
# Uma vez, depois de revisar os achados atuais:
dataset-integrity-auditor ./dataset --write-baseline baseline.json

# No CI:
dataset-integrity-auditor ./dataset --baseline baseline.json --csv audit.csv
```

Achado conhecido continua aparecendo no JSON, HTML e CSV, marcado como conhecido. Ele só não reprova. Achado novo reprova conforme `--fail-on`. Achado que sumiu aparece como resolvido no relatório.

O fingerprint do achado usa severidade, tipo, caminhos e detalhes, sem o `cluster_id` ordinal de apresentação: inserir outro cluster antes não transforma achado conhecido em novo. Se o grupo muda de caminho ou de composição, ele conta como achado novo e o antigo como resolvido. Revise antes de regravar o baseline; baseline não é lixeira.

### Comparar duas auditorias

Para saber o que mudou entre uma auditoria e outra, compare relatórios JSON ou baselines:

```bash
dataset-integrity-auditor compare relatorio-antigo.json relatorio-novo.json \
  --json comparacao.json --html comparacao.html --csv comparacao.csv
```

A saída separa achados **novos**, **resolvidos** e que **continuam**, pelo mesmo fingerprint do baseline, e mostra as métricas do resumo que mudaram. Código de saída: `1` se houver achado novo no critério de `--fail-on-added` (padrão: qualquer um), `0` se não houver, `2` para arquivo inválido. Baseline pode ser comparado com relatório completo e vice-versa.

Grave os relatórios fora do dataset. A CLI recusa caminho de saída dentro da pasta auditada e também recusa sobrescrever manifesto, configuração, baseline ou qualquer imagem listada no manifesto.

## Códigos de saída

| Código | Significado |
| ---: | --- |
| `0` | Sem achado novo que reprove, ou baseline gravado com `--write-baseline`. |
| `1` | Achado novo dentro do critério de `--fail-on`. Sem baseline, qualquer achado reprova por padrão. |
| `2` | Erro de uso ou entrada: diretório inexistente, split inválido, configuração/baseline inválido, limiar inválido ou saída dentro do dataset. |

Isso permite usar a ferramenta como trava de CI:

```bash
dataset-integrity-auditor ./dataset --json audit.json --html audit.html
```

Se houver vazamento, corrupção, duplicata ou desbalanceamento no limiar ou acima dele, o job falha com código `1` e os relatórios ficam disponíveis como artefatos.

## Exemplo sintético reproduzível

O repositório inclui um gerador de dataset sintético. Ele não baixa dados e cria, de propósito, vazamento exato, duplicata visual, cópia recortada e girada, imagem corrompida, desbalanceamento, imagem em branco, borrada, miniatura e faixa de proporção extrema. Também gera `manifest.csv`, `manifest.jsonl` e `annotations.coco.json` equivalentes às pastas.

```bash
python scripts/generate_demo_dataset.py \
  --output examples/synthetic-dataset

dataset-integrity-auditor examples/synthetic-dataset \
  --config examples/dataset-audit.toml \
  --json examples/demo-report.json \
  --html examples/demo-report.html \
  --csv examples/demo-report.csv \
  --sarif examples/demo-report.sarif \
  --write-baseline examples/demo-baseline.json

dataset-integrity-auditor compare \
  examples/demo-baseline.json examples/demo-report.json \
  --json examples/demo-comparison.json \
  --html examples/demo-comparison.html \
  --csv examples/demo-comparison.csv
```

Sem `--write-baseline`, o comando retorna código `1`, porque o dataset de demonstração contém problemas intencionais. Com `--write-baseline`, ele grava o baseline e retorna `0`.

![Terminal executando a auditoria no dataset sintético: 18 imagens, 17 válidas, 1 corrompida, 4 achados críticos, 6 alertas e código de saída 1](docs/assets/terminal-demo.png)

As imagens sintéticas são geradas localmente e ficam fora do Git. Para recriar o mesmo diretório depois, use `--force`; ele só apaga diretório criado por esse script. Relatórios de demonstração versionados:

- `examples/demo-report.json`
- `examples/demo-report.html`
- `examples/demo-report.csv`
- `examples/demo-report.sarif`
- `examples/demo-baseline.json`
- `examples/demo-comparison.json`, `examples/demo-comparison.html` e `examples/demo-comparison.csv`
- `examples/dataset-audit.toml`

## Saída

### JSON

O JSON contém, entre outros campos:

- `summary`: totais, corrompidas, grupos duplicados, vazamentos e achados.
- `splits`: contagens por split, classes, razão de desbalanceamento e classes ausentes.
- `corrupt_images`: arquivos ilegíveis e erro encontrado.
- `exact_duplicate_groups`: grupos com o mesmo SHA-256.
- `visual_duplicate_groups` e `visual_duplicate_pairs`: grupos e pares por dHash ou hash robusto; cada par traz `method`.
- `visual_duplicate_clusters`: os mesmos grupos resumidos com representante, membros, pares e distâncias.
- `splits`: também traz `proportion`, `expected_proportion` e `proportion_difference`.
- `input`: se a entrada foi pasta ou manifesto, com formato detectado, nome e número de itens.
- `class_quality`: por classe, válidas/total, corrompidas, contagem por split, faixa/mediana de largura e altura, proporção, brilho médio, imagens quase brancas/sólidas, borradas, resolução extrema, mediana de nitidez e imagens em duplicata/vazamento.
- `leakage`: vazamentos exatos e visuais separados.
- `findings`: achados com severidade, tipo, mensagem, caminhos, fingerprint e marca de baseline.
- `baseline`: conhecidos, novos e resolvidos quando um baseline é usado.
- `images`: inventário com caminho relativo, split, classe, tamanho, SHA-256, dimensões, dHash, hashes robustos, histograma de brilho, métricas de brilho e `sharpness_score`.
- `summary.visual_duplicate_pairs_total`, `dhash_duplicate_pairs_total`, `robust_duplicate_pairs_total`, `visual_duplicate_pairs_reported` e `visual_duplicate_pairs_truncated`: quantos pares existem por método, quantos foram listados e se houve amostragem.

O relatório não grava o caminho absoluto do dataset; `dataset_root` traz só o nome da pasta.

### HTML

O HTML é um único arquivo, sem JavaScript e sem dependência externa. Ele pode ser aberto localmente ou anexado como artefato de CI. Achado conhecido do baseline ganha a marca “Conhecido”, mas continua visível.

### SARIF

Com `--sarif`, cada achado vira um resultado SARIF 2.1.0 com regra própria, nível `error` para crítico e `warning` para alerta, localização no primeiro caminho do achado com percent-encoding de URI e fingerprint estável em `partialFingerprints`. Achado conhecido da baseline leva `suppressions` externa aceita. Achado sem caminho próprio, como proporção de split, aponta para o diretório do split e leva os detalhes em `properties`.

### CSV

Com `--csv`, cada achado vira uma linha com severidade, tipo, mensagem, caminhos separados por `;`, fingerprint, marca de baseline e detalhes em JSON. Serve para planilha, filtro rápido e automação que não quer ler o relatório inteiro.

## Decisões técnicas

- **Local por padrão:** nenhuma imagem sai da máquina. Isso importa porque dataset costuma conter dado sensível ou licenciado.
- **SHA-256 para duplicata exata:** prova byte a byte, sem ambiguidade.
- **dHash para duplicata visual:** rápido, explicável e suficiente para detectar cópia com leve mudança de brilho/compressão. Não é reconhecimento semântico.
- **Hash robusto multivista:** pHash DCT de recortes centrais de 100%, 80% e 64%, rotações de 90 graus e vista alinhada pelo eixo principal. Só entra como par adicional quando o dHash perdeu, com limiar padrão de 2 em 64 bits e trava de histograma de brilho. É calibração conservadora, não prova semântica; desligue com `--no-robust-hash` se o seu dataset tiver muitas imagens padronizadas.
- **Estatística sem lista de pares:** contagem, distância média/mínima/máxima, pares entre splits e representante do cluster são calculados por multiplicidade dos grupos de hash em duas passadas. A amostra do relatório é escolhida por ordinal; só `--max-duplicate-pairs 0` materializa todos os pares, porque foi o pedido.
- **EXIF antes do hash:** foto de celular costuma vir girada só no metadado. A orientação é aplicada antes de medir e hashear, senão a mesma foto em pé e deitada pareceria duas imagens diferentes.
- **Relatório antes de correção:** a ferramenta aponta; quem decide apagar, mover ou manter é o dono do dataset. Correção automática destruiria evidência e poderia remover exemplo legítimo.
- **Exit code como contrato:** a CLI foi desenhada para CI, não só para leitura humana.
- **Índice por bandas no dHash:** com limiar até 10, o hash é dividido em limiar+1 bandas e só pares com uma banda igual são comparados. Se a distância total cabe no limiar, alguma banda precisa ser igual, então nenhum par válido fica de fora. Hashes repetidos são agrupados antes da comparação.
- **Pillow como dependência principal:** em Python 3.10, `tomli` entra só para ler TOML; de 3.11 em diante usa a biblioteca padrão.

## Limites honestos

- dHash pode gerar falso positivo em imagens muito parecidas por natureza, como fundo branco, documentos ou objetos padronizados.
- Recorte fora do centro, recorte abaixo de 64%, espelhamento, colagem, troca de fundo ou mudança semântica podem escapar dos dois hashes. Rotação só no EXIF é corrigida antes do hash; rotação gravada é coberta nas vistas de 90 graus e, quando o eixo principal é estável, na vista alinhada.
- Hash robusto pode gerar falso positivo em imagem padronizada, simétrica ou com pouco conteúdo. O limiar padrão é baixo e há trava de histograma, mas confira o cluster antes de apagar qualquer coisa.
- A ferramenta não verifica se o rótulo está correto. Uma imagem de cachorro dentro de `gatos/` continua sendo problema humano ou de outro validador.
- A ferramenta não prova ausência total de vazamento; ela prova os vazamentos detectáveis por hash exato, dHash e hash robusto nos limiares escolhidos.
- Arquivos dentro dos splits fora das extensões suportadas são ignorados e contados em `summary.ignored_files`. Arquivos soltos na raiz do dataset não entram na auditoria.
- Qualidade de imagem é medida em miniatura de até 256px em tons de cinza, com transparência composta sobre branco. É alerta para revisar, não prova de imagem inútil: documento escaneado, produto em fundo branco e máscara legítima podem cair nele. Ajuste os limiares ou desligue `image_quality`/`resolution`.
- Borrão usa energia média do gradiente na mesma miniatura. Foto naturalmente suave, fundo desfocado intencional e imagem pequena ampliada podem cair no alerta; imagem com textura forte pode estar borrada e passar. Compare o `sharpness_score` dentro do próprio dataset e ajuste `--blur-threshold` ou desligue a regra `blur`.
- Em GIF/WebP animado, o dHash usa o quadro que o Pillow entrega ao abrir o arquivo; os outros quadros não são comparados.
- Grupo visual é transitivo: se A parece com B e B parece com C, os três caem no mesmo grupo, mesmo que A e C estejam acima do limiar entre si. Confira os pares em `visual_duplicate_pairs`.
- Imagem acima do limite de pixels do Pillow é barrada pelo cabeçalho, antes de decodificar, e entra como ilegível.
- Com limiar visual acima de 10, a comparação volta a varrer todos os pares de hashes únicos. Limiar alto também aumenta falso positivo; use com motivo.
- Se houver milhares de imagens visualmente iguais, a lista de pares do relatório é limitada por padrão a 10.000 pares amostrados de forma espalhada, sem materializar todos os pares para contar ou resumir o cluster. O total real fica em `summary.visual_duplicate_pairs_total`. Use `--max-duplicate-pairs 0` só se você realmente quer todos os pares no arquivo; aí a lista inteira é gerada por pedido explícito.
- Manifesto externo autorizado continua sendo leitura de arquivo local escolhido por você. Não use `--allow-external-manifest-paths` com manifesto de origem não confiável.

Extensões suportadas: `.bmp`, `.gif`, `.jpeg`, `.jpg`, `.png`, `.tif`, `.tiff` e `.webp`.

## Desenvolvimento

```bash
python -m pip install -e ".[dev]"
python -m unittest discover -s tests -v
```

Qualidade:

```bash
ruff check src tests scripts
mypy src/dataset_integrity_auditor
```

O workflow em `.github/workflows/ci.yml` roda testes e smoke test em Ubuntu, Windows e macOS, Python 3.10–3.12; lint e typecheck rodam no Ubuntu com Python 3.12.

Para contribuir, veja `CONTRIBUTING.md`. Para relatar problema de segurança, veja `SECURITY.md`.

## Licença

MIT. Veja `LICENSE`.
