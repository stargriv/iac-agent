---
mode: ask
description: "Generate Terraform from a repository using the local iac-agent pipeline with validation retries."
---

Generate deployable Terraform for this repository input:

- repository: ${input:repository:Repository path or git URL}
- output_dir: ${input:output_dir:Output directory|generated-iac}
- analysis_mode: ${input:analysis_mode:Analysis mode (heuristic or copilot)|heuristic}
- model: ${input:model:Copilot model|gpt-5.4}
- validation_endpoint: ${input:validation_endpoint:Validator endpoint|http://127.0.0.1:8000}
- max_validation_attempts: ${input:max_validation_attempts:Max validation attempts|3}

Execution requirements:

1. Run from workspace root.
2. Execute:

```bash
python -m iac_agent.cli "${input:repository}" \
  --output-dir "${input:output_dir}" \
  --analysis-mode "${input:analysis_mode}" \
  --model "${input:model}" \
  --validation-endpoint "${input:validation_endpoint}" \
  --max-validation-attempts ${input:max_validation_attempts}
```

3. If import fails, rerun with PYTHONPATH=src.
4. Summarize outputs from metadata and validation in plain language.
5. List generated files and recommended terraform init/plan commands.
