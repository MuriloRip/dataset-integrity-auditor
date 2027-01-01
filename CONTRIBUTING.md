# Contribuindo

Obrigado por querer melhorar o Dataset Integrity Auditor.

## Antes de abrir uma mudança

- Mantenha o escopo: auditoria local de dataset de classificação de imagens. Treinar modelo, corrigir dataset automaticamente e enviar dados para serviço externo estão fora do projeto.
- Não inclua dataset real, imagem com direito de terceiros, segredo ou caminho pessoal em teste, exemplo ou relatório.
- Mudança de comportamento precisa de teste. Correção de bug deve trazer um caso que falhava antes.
- Atualize README e CHANGELOG quando comando, saída, código de saída ou limite mudar.

## Ambiente

Requer Python 3.10 ou superior.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

No Windows, ative o ambiente com `.venv\Scripts\activate`.

## Verificação

Rode antes de enviar:

```bash
ruff check src tests scripts
mypy src/dataset_integrity_auditor
python -m unittest discover -s tests -v
```

E confira o exemplo sintético:

```bash
python scripts/generate_demo_dataset.py --output /tmp/dataset-integrity-demo
dataset-integrity-auditor /tmp/dataset-integrity-demo \
  --json /tmp/demo-report.json --html /tmp/demo-report.html
```

O segundo comando deve terminar com código `1`, porque o exemplo tem problemas plantados.

## Relato de bug

Informe versão da ferramenta, versão do Python, sistema operacional, comando usado, estrutura de pastas sem dados sensíveis e o que você esperava. Se puder, monte um dataset sintético mínimo que reproduza o problema.
