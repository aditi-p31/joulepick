# Bundled data

`p1_per_task_energy.csv` is `per_task_energy.csv` from the dataset
"code-llm-gguf-energy-per-solve" (https://huggingface.co/datasets/aditiPatodiya/code-llm-gguf-energy-per-solve),
by Aditi Patodiya, licensed CC BY 4.0. It is unchanged (SHA-256 starts cbbfa010e6dcda9a). It holds one row per
model file and task: 24 Qwen2.5-Coder GGUF files times 542 EvalPlus tasks, with the task's marginal energy on the
CPU, GPU and memory rails (count rule) and whether the task was solved.

`p1_listed_gb.json` holds the file sizes `ollama list` showed for the same 24 files.

`p1_expected.json` holds the picks, runners-up, test results and ratios the paper reports, so that
`joulepick p1-check` can confirm this tool's selection code gives the same answers from the same data.

Source paper: A. Patodiya, "Choosing Quantized Code LLMs by File Size and Energy per Solved Task",
arXiv:2611.17605. Full package with power logs and analysis script: https://doi.org/10.5281/zenodo.24016482
