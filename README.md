# JoulePick

**Which local code model should you download? JoulePick tests them on your own machine and tells you.**

The biggest model that fits is not always the best choice. On a MacBook Air, a 7B model squeezed to 2 bits solved no more tasks than a 3B model at 4 bits, and it used twice the energy:

| Model file | Tasks solved | Energy per solved task |
|---|---|---|
| Qwen2.5-Coder 3B, q4_K_M | **366** of 542 | **69 J** |
| Qwen2.5-Coder 7B, q2_K | 363 of 542 | 141 J |

## Try it without a model

[See the results in your browser](https://huggingface.co/spaces/aditiPatodiya/joulepick), or recompute the paper's pick for every download size:

```sh
pip install joulepick
joulepick p1-check
```

Look for the lines with `pick`. For 2 GB it is the 3B model at q4_K_M.

## Compare models on your machine

You need [Ollama](https://ollama.com) and a Mac with Apple Silicon (`brew install macmon`), or Linux with an NVIDIA GPU (`pip install "joulepick[nvidia]"`, experimental).

```sh
ollama pull qwen2.5-coder:0.5b-instruct-q4_K_M
ollama pull qwen2.5-coder:1.5b-instruct-q4_K_M
joulepick run qwen2.5-coder:0.5b-instruct-q4_K_M qwen2.5-coder:1.5b-instruct-q4_K_M
```

You get one pick for each download size. This is a shortened example from a real run:

```
budget                                pick  solved  J/solve             evidence
0.5 GB  qwen2.5-coder:0.5b-instruct-q4_K_M      20     48.8  only file that fits
1 GB    qwen2.5-coder:1.5b-instruct-q4_K_M      31     58.3     significant lead
```

This quick run uses 50 coding tasks. Before you decide, run all 542: add `--suite full --out full-run`. A large model can take several hours.

## What else it can do

- **Test on your own tasks** instead of a benchmark: [`joulepick own-tasks`](https://github.com/aditi-p31/joulepick/blob/main/docs/own-tasks.md) (new in 0.2.0)
- **Ask your coding agent to do it:** [install the skill](https://github.com/aditi-p31/joulepick/blob/main/docs/agent-skill.md) for Claude Code, Codex, Cursor and others
- <a id="compare-two-files-from-a-saved-csv"></a>**See which tasks only one model solves:** [compare two saved results](https://github.com/aditi-p31/joulepick/blob/main/docs/reference.md#compare-two-files-from-a-saved-csv)
- **Check that a result holds** when you measure again: [repeat runs](https://github.com/aditi-p31/joulepick/blob/main/docs/repeats.md)

## Why you can trust the pick

- Failed answers count too. A model that is often wrong pays for it.
- The power your computer uses at rest is subtracted.
- A statistical test tells you if the winner is really ahead. If not, the report says so.
- JoulePick checks its power meter and its scoring before it measures, and it marks results that something disturbed.

## Before you start

- Plug in your laptop and close other apps.
- The scoring runs code that the models write. Use a virtual machine or a container if that worries you.
- Compare models on the same machine. The energy numbers are estimates, so trust the ratios more than the joules.

**More:** [all options and limits](https://github.com/aditi-p31/joulepick/blob/main/docs/reference.md) · [how it measures](https://github.com/aditi-p31/joulepick/blob/main/docs/reference.md#how-it-measures) · [known issues](https://github.com/aditi-p31/joulepick/blob/main/docs/reference.md#known-issues) · [changes](https://github.com/aditi-p31/joulepick/blob/main/CHANGELOG.md) · [tell us what you measured](https://github.com/aditi-p31/joulepick/issues/new?template=comparison.md)

## Cite

JoulePick comes from the paper [*Choosing Quantized Code LLMs by File Size and Energy per Solved Task*](https://arxiv.org/abs/2611.17605):

```bibtex
@misc{patodiya2026choosing,
  author = {Patodiya, Aditi},
  title  = {Choosing Quantized Code {LLMs} by File Size and Energy per Solved Task},
  year   = {2026},
  eprint = {2611.17605},
  archivePrefix = {arXiv},
  primaryClass = {cs.SE},
  doi    = {10.48550/arXiv.2611.17605}
}
```

To cite the software, use [10.5281/zenodo.24956805](https://doi.org/10.5281/zenodo.24956805) ([BibTeX](https://github.com/aditi-p31/joulepick/blob/main/docs/reference.md#cite)). The code is MIT licensed. The paper's data in the package is CC BY 4.0.
