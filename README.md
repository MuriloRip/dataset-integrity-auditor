# Dataset Integrity Auditor

Auditor local de integridade para datasets de classificação de imagens.

Um dataset pode parecer pronto e ainda assim produzir uma métrica falsa: a mesma imagem aparece no treino e no teste, uma foto quase idêntica vaza entre splits, arquivos corrompidos quebram o pipeline e uma classe domina as outras. O **Dataset Integrity Auditor** encontra esses problemas antes do treino, sem enviar imagens para a nuvem e sem tentar corrigir o dataset automaticamente.

![Relatório HTML gerado a partir do dataset sintético, com 16 imagens, 1 corrompida, vazamentos exato e visual, tabela de splits e achados críticos](docs/assets/relatorio-html.png)

![Diagrama do fluxo: dataset em pastas ou manifesto passa pela auditoria com SHA-256, dHash, EXIF, qualidade e contagem de splits, e gera relatórios HTML, JSON, CSV e SARIF](docs/assets/fluxo-auditoria.png)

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

## O que ele verifica

- Imagens corrompidas ou ilegíveis.
- Duplicatas exatas por SHA-256.
- Duplicatas visuais prováveis por dHash, com limiar configurável e orientação EXIF aplicada antes do hash.
- Vazamento exato ou visual entre splits diferentes.
- Contagem de imagens por split e por classe.
- Desbalanceamento por classe e classe ausente em split.
- Proporção dos splits fora do esperado, quando configurada.
- Imagem quase em branco ou quase sólida, sem variação útil de brilho.
- Resolução extrema: lado abaixo do mínimo, acima do máximo ou proporção largura/altura exagerada.
- Qualidade resumida por classe: contagens por split, faixa de tamanho, brilho médio e quantas imagens caíram em cada alerta.
- Clusters de duplicatas visuais com representante e distâncias, para revisar grupo grande sem ler par por par.
- Relatório JSON estruturado para automação.
- Relatório HTML autocontido para leitura humana.
- CSV opcional, uma linha por achado.
- SARIF 2.1.0 opcional, para code scanning.
- Configuração opcional em TOML ou JSON.
- Baseline de achados conhecidos para CI falhar só no que é novo.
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
- `--manifest caminho`: lê os splits de um manifesto CSV/JSON em vez das pastas.
- `--blank-white-ratio 0.98`: fração de pixels quase brancos que gera alerta de imagem em branco.
- `--solid-stddev 2.0`: desvio de brilho máximo para alerta de imagem quase sólida.
- `--min-dimension 32` e `--max-dimension 8192`: menor e maior lado aceitos, em pixels.
- `--max-aspect-ratio 10`: proporção largura/altura máxima aceita.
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

O fingerprint do achado usa severidade, tipo, caminhos e detalhes. Se o grupo muda de caminho ou de composição, ele conta como achado novo e o antigo como resolvido. Revise antes de regravar o baseline; baseline não é lixeira.

Grave os relatórios fora do dataset. A CLI recusa caminho de saída dentro da pasta auditada, para o relatório não virar parte dos dados nem sobrescrever uma imagem.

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

O repositório inclui um gerador de dataset sintético. Ele não baixa dados e cria, de propósito, vazamento exato, duplicata visual, imagem corrompida, desbalanceamento, imagem em branco, miniatura e faixa de proporção extrema. Também gera `manifest.csv` equivalente às pastas.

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
```

Sem `--write-baseline`, o comando retorna código `1`, porque o dataset de demonstração contém problemas intencionais. Com `--write-baseline`, ele grava o baseline e retorna `0`.

![Terminal executando a auditoria no dataset sintético: 16 imagens, 15 válidas, 1 corrompida, 3 achados críticos, 5 alertas e código de saída 1](docs/assets/terminal-demo.png)

As imagens sintéticas são geradas localmente e ficam fora do Git. Para recriar o mesmo diretório depois, use `--force`; ele só apaga diretório criado por esse script. Relatórios de demonstração versionados:

- `examples/demo-report.json`
- `examples/demo-report.html`
- `examples/demo-report.csv`
- `examples/demo-report.sarif`
- `examples/demo-baseline.json`
- `examples/dataset-audit.toml`

## Saída

### JSON

O JSON contém, entre outros campos:

- `summary`: totais, corrompidas, grupos duplicados, vazamentos e achados.
- `splits`: contagens por split, classes, razão de desbalanceamento e classes ausentes.
- `corrupt_images`: arquivos ilegíveis e erro encontrado.
- `exact_duplicate_groups`: grupos com o mesmo SHA-256.
- `visual_duplicate_groups` e `visual_duplicate_pairs`: grupos e pares por dHash.
- `visual_duplicate_clusters`: os mesmos grupos resumidos com representante, membros, pares e distâncias.
- `splits`: também traz `proportion`, `expected_proportion` e `proportion_difference`.
- `input`: se a entrada foi pasta ou manifesto, com nome e número de itens.
- `class_quality`: por classe, válidas/total, corrompidas, contagem por split, faixa/mediana de largura e altura, proporção, brilho médio, imagens quase brancas/sólidas, resolução extrema e imagens em duplicata/vazamento.
- `leakage`: vazamentos exatos e visuais separados.
- `findings`: achados com severidade, tipo, mensagem, caminhos, fingerprint e marca de baseline.
- `baseline`: conhecidos, novos e resolvidos quando um baseline é usado.
- `images`: inventário com caminho relativo, split, classe, tamanho, SHA-256, dimensões, dHash e métricas de brilho.

O relatório não grava o caminho absoluto do dataset; `dataset_root` traz só o nome da pasta.

### HTML

O HTML é um único arquivo, sem JavaScript e sem dependência externa. Ele pode ser aberto localmente ou anexado como artefato de CI. Achado conhecido do baseline ganha a marca “Conhecido”, mas continua visível.

### SARIF

Com `--sarif`, cada achado vira um resultado SARIF 2.1.0 com regra própria, nível `error` para crítico e `warning` para alerta, localização no primeiro caminho do achado e fingerprint estável em `partialFingerprints`. Achado sem caminho próprio, como proporção de split, aponta para o diretório do split e leva os detalhes em `properties`.

### CSV

Com `--csv`, cada achado vira uma linha com severidade, tipo, mensagem, caminhos separados por `;`, fingerprint, marca de baseline e detalhes em JSON. Serve para planilha, filtro rápido e automação que não quer ler o relatório inteiro.

## Decisões técnicas

- **Local por padrão:** nenhuma imagem sai da máquina. Isso importa porque dataset costuma conter dado sensível ou licenciado.
- **SHA-256 para duplicata exata:** prova byte a byte, sem ambiguidade.
- **dHash para duplicata visual:** rápido, explicável e suficiente para detectar cópia com leve mudança de brilho/compressão. Não é reconhecimento semântico.
- **EXIF antes do hash:** foto de celular costuma vir girada só no metadado. A orientação é aplicada antes de medir e hashear, senão a mesma foto em pé e deitada pareceria duas imagens diferentes.
- **Relatório antes de correção:** a ferramenta aponta; quem decide apagar, mover ou manter é o dono do dataset. Correção automática destruiria evidência e poderia remover exemplo legítimo.
- **Exit code como contrato:** a CLI foi desenhada para CI, não só para leitura humana.
- **Índice por bandas no dHash:** com limiar até 10, o hash é dividido em limiar+1 bandas e só pares com uma banda igual são comparados. Se a distância total cabe no limiar, alguma banda precisa ser igual, então nenhum par válido fica de fora. Hashes repetidos são agrupados antes da comparação.
- **Pillow como dependência principal:** em Python 3.10, `tomli` entra só para ler TOML; de 3.11 em diante usa a biblioteca padrão.

## Limites honestos

- dHash pode gerar falso positivo em imagens muito parecidas por natureza, como fundo branco, documentos ou objetos padronizados.
- dHash pode não detectar recorte forte, rotação gravada nos pixels, espelhamento agressivo, colagem ou mudança semântica. Rotação só no EXIF é corrigida antes do hash.
- A ferramenta não verifica se o rótulo está correto. Uma imagem de cachorro dentro de `gatos/` continua sendo problema humano ou de outro validador.
- A ferramenta não prova ausência total de vazamento; ela prova os vazamentos detectáveis por hash exato e dHash no limiar escolhido.
- Arquivos dentro dos splits fora das extensões suportadas são ignorados e contados em `summary.ignored_files`. Arquivos soltos na raiz do dataset não entram na auditoria.
- Qualidade de imagem é medida em miniatura de até 256px em tons de cinza, com transparência composta sobre branco. É alerta para revisar, não prova de imagem inútil: documento escaneado, produto em fundo branco e máscara legítima podem cair nele. Ajuste os limiares ou desligue `image_quality`/`resolution`.
- Em GIF/WebP animado, o dHash usa o quadro que o Pillow entrega ao abrir o arquivo; os outros quadros não são comparados.
- Grupo visual é transitivo: se A parece com B e B parece com C, os três caem no mesmo grupo, mesmo que A e C estejam acima do limiar entre si. Confira os pares em `visual_duplicate_pairs`.
- Imagem acima do limite de pixels do Pillow é tratada como ilegível, em vez de ser decodificada sem limite.
- Com limiar visual acima de 10, a comparação volta a varrer todos os pares de hashes únicos. Limiar alto também aumenta falso positivo; use com motivo.
- Se houver milhares de imagens visualmente iguais, a lista de pares do relatório cresce muito, porque cada par é registrado. O agrupamento ajuda a achar os pares, mas não encolhe uma saída que é grande por natureza.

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

O workflow em `.github/workflows/ci.yml` roda lint, typecheck, testes em Python 3.10–3.12 e um smoke test do dataset sintético.

Para contribuir, veja `CONTRIBUTING.md`. Para relatar problema de segurança, veja `SECURITY.md`.

## Licença

MIT. Veja `LICENSE`.
