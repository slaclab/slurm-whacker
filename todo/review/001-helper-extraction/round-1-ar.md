The architecture review is complete and written to:

`/sdf/home/y/ytl/k8s/slurm/slurm-whacker/todo/review/001-helper-extraction/round-1-ar.md`

Key findings:

1. **Undercount of parsing sites** — actual duplication is 8 memory + 7 GPU locations (not 6+5 as documented). Three additional post-normalization sites (lines 2820, 3682, 4010) should NOT be converted.

2. **GPU parser must handle two delimiter formats** — colon-delimited from squeue `%b` (`gpu:a100:2`) AND equals-delimited from scontrol TRES strings (`gres/gpu=2`). The task plan only tests colon format.

3. **`parse_tres_value` (line 2340) is a third existing parser** — called 15+ times in the decision engine. It operates on already-normalized values and should remain separate. The relationship must be documented.

4. **Placement recommendation** — define `parse_memory_to_gb` BEFORE `convert_memory_to_gb` (not after), since convert will delegate to it.

5. **`get_node_job_statistics` has an unlisted inline AllocTRES parsing block** (lines 2154-2185) that is a 7th caller for both memory and GPU parsing.

**Status: PASS WITH WARNINGS** — proceed after incorporating the 5 warnings into the task plan.
