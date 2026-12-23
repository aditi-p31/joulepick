# Does the winner stay the winner?

Run the same model twice and it can solve different tasks. JoulePick can measure several passes and tell you if its pick holds.

## See it in ten seconds

From a copy of the repository, with Python 3.9 or newer. You need no model:

```sh
python3 examples/repeat_demo.py --out repeat-demo
```

The example compares two made-up models over two passes:

| Model | Solved in pass 1 | Solved in pass 2 |
|---|---|---|
| A | **2 of 2** | 1 of 2 |
| B | 1 of 2 | **2 of 2** |

After one pass you would choose A. After the second you would choose B. So JoulePick recommends neither: `recommendation` is `null`, and `withheld_because` gives the reasons.

## Do it with your models

1. Measure two passes and save the answers:

   ```sh
   joulepick run qwen2.5-coder:1.5b qwen2.5-coder:3b \
     --suite full --repeats 2 --defer-scoring --out ../repeat-run
   ```

2. Check the measurements: `joulepick repeat-check ../repeat-run`
3. Score the answers in a separate Linux machine, because this step runs code that the models wrote. [Here is how](repeats-reference.md#optional-scoring-worker-for-linux).
4. Get the report with the score file from step 3:

   ```sh
   joulepick repeat-report ../repeat-run --verdicts verdicts.json --budgets 1,2,4
   ```

## When you get a recommendation

- The same model leads in every pass.
- Every model solved at least ten tasks in each pass.
- Nothing disturbed the measurement.

It holds for this computer and these tasks.

**More:** [all options, exit codes for scripts, and how to read the numbers](repeats-reference.md)
