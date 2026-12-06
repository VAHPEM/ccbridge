# Big output
- WebFetch / curl of docs: save to a file under the run dir and `rg -n` it. Never read a page > 20k chars whole.
- Bash: `cmd > out.txt 2>&1; tail -n 20 out.txt`. Read of a file > 600 lines needs offset/limit.
