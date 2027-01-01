# Dataset Integrity Auditor

Auditor local de integridade para datasets de classificação de imagens.

Um dataset pode parecer pronto e ainda assim produzir uma métrica falsa: a mesma imagem aparece no treino e no teste, uma foto quase idêntica vaza entre splits, arquivos corrompidos quebram o pipeline e uma classe domina as outras. O **Dataset Integrity Auditor** encontra esses problemas antes do treino, sem enviar imagens para a nuvem e sem tentar corrigir o dataset automaticamente.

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

## O que ele verifica

- Imagens corrompidas ou ilegíveis.
- Duplicatas exatas por SHA-256.
- Duplicatas visuais prováveis por dHash, com limiar configurável.
- Vazamento exato ou visual entre splits diferentes.
- Contagem de imagens por split e por classe.
- Desbalanceamento por classe e classe ausente em split.
- Relatório JSON estruturado para automação.
- Relatório HTML autocontido para leitura humana.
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
- `--no-json` e `--no-html`: desliga a geração de um dos relatórios.
- `--version`: mostra a versão instalada.

Grave os relatórios fora do dataset. A CLI recusa caminho de saída dentro da pasta auditada, para o relatório não virar parte dos dados nem sobrescrever uma imagem.

## Códigos de saída

| Código | Significado |
| ---: | --- |
| `0` | Auditoria concluída sem achados. |
| `1` | Auditoria concluída com achados críticos ou alertas. |
| `2` | Erro de uso ou entrada: diretório inexistente, nenhum split, split duplicado, nenhuma imagem suportada, limiar inválido ou relatório dentro do dataset. |

Isso permite usar a ferramenta como trava de CI:

```bash
dataset-integrity-auditor ./dataset --json audit.json --html audit.html
```

Se houver vazamento, corrupção, duplicata ou desbalanceamento no limiar ou acima dele, o job falha com código `1` e os relatórios ficam disponíveis como artefatos.

## Exemplo sintético reproduzível

O repositório inclui um gerador de dataset sintético. Ele não baixa dados e cria, de propósito, vazamento exato, duplicata visual, imagem corrompida e desbalanceamento.

```bash
python scripts/generate_demo_dataset.py \
  --output examples/synthetic-dataset

dataset-integrity-auditor examples/synthetic-dataset \
  --json examples/demo-report.json \
  --html examples/demo-report.html
```

O comando de auditoria deve retornar código `1`, porque o dataset de demonstração contém problemas intencionais.

As imagens sintéticas são geradas localmente e ficam fora do Git. Para recriar o mesmo diretório depois, use `--force`; ele só apaga diretório criado por esse script. Relatórios de demonstração versionados:

- `examples/demo-report.json`
- `examples/demo-report.html`

## Saída

### JSON

O JSON contém, entre outros campos:

- `summary`: totais, corrompidas, grupos duplicados, vazamentos e achados.
- `splits`: contagens por split, classes, razão de desbalanceamento e classes ausentes.
- `corrupt_images`: arquivos ilegíveis e erro encontrado.
- `exact_duplicate_groups`: grupos com o mesmo SHA-256.
- `visual_duplicate_groups` e `visual_duplicate_pairs`: grupos e pares por dHash.
- `leakage`: vazamentos exatos e visuais separados.
- `findings`: achados normalizados com severidade, tipo, mensagem e caminhos.
- `images`: inventário com caminho relativo, split, classe, tamanho, SHA-256, dimensões e dHash.

O relatório não grava o caminho absoluto do dataset; `dataset_root` traz só o nome da pasta.

### HTML

O HTML é um único arquivo, sem JavaScript e sem dependência externa. Ele pode ser aberto localmente ou anexado como artefato de CI.

## Decisões técnicas

- **Local por padrão:** nenhuma imagem sai da máquina. Isso importa porque dataset costuma conter dado sensível ou licenciado.
- **SHA-256 para duplicata exata:** prova byte a byte, sem ambiguidade.
- **dHash para duplicata visual:** rápido, explicável e suficiente para detectar cópia com leve mudança de brilho/compressão. Não é reconhecimento semântico.
- **Relatório antes de correção:** a ferramenta aponta; quem decide apagar, mover ou manter é o dono do dataset. Correção automática destruiria evidência e poderia remover exemplo legítimo.
- **Exit code como contrato:** a CLI foi desenhada para CI, não só para leitura humana.
- **Somente Pillow como dependência de runtime:** instalação simples e superfície pequena.

## Limites honestos

- dHash pode gerar falso positivo em imagens muito parecidas por natureza, como fundo branco, documentos ou objetos padronizados.
- dHash pode não detectar recorte forte, rotação, espelhamento agressivo, colagem ou mudança semântica.
- A ferramenta não verifica se o rótulo está correto. Uma imagem de cachorro dentro de `gatos/` continua sendo problema humano ou de outro validador.
- A ferramenta não prova ausência total de vazamento; ela prova os vazamentos detectáveis por hash exato e dHash no limiar escolhido.
- Arquivos dentro dos splits fora das extensões suportadas são ignorados e contados em `summary.ignored_files`. Arquivos soltos na raiz do dataset não entram na auditoria.
- Em GIF/WebP animado, o dHash usa o quadro que o Pillow entrega ao abrir o arquivo; os outros quadros não são comparados.
- Grupo visual é transitivo: se A parece com B e B parece com C, os três caem no mesmo grupo, mesmo que A e C estejam acima do limiar entre si. Confira os pares em `visual_duplicate_pairs`.
- Imagem acima do limite de pixels do Pillow é tratada como ilegível, em vez de ser decodificada sem limite.
- A comparação visual é quadrática no número de imagens válidas. Para datasets muito grandes, rode por subconjunto ou aumente a máquina; a v1 prioriza clareza e determinismo.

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
