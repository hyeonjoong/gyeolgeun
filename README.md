# gyeolgeun

Lists the callers, tests and documents that a Claude Code session changed code for but never looked at.

A diff shows what an agent changed. It does not show that three other files call the changed function and were never opened. A 2026 study of coding agent runs found cases where an edit was made and the code that depends on it was left as it was, including patches that passed the original task evaluation ([arXiv 2611.29242](https://arxiv.org/abs/2611.29242)). In the same study, a prompt that asked for a review of dependencies after an edit reduced these omissions under the tested conditions.

Gyeolgeun is Korean for being absent. The tool reads the session file, works out what was changed and what had been shown, and lists the difference.

[한국어 안내](https://github.com/hyeonjoong/gyeolgeun/blob/main/README.ko.md) | [Design notes (Korean)](https://github.com/hyeonjoong/gyeolgeun/blob/main/docs/planning.ko.md)

## Output

From a real run. Haiku was asked to "make net_price return None when gross is negative" in one file:

```
1 file changed, 1 changed name. 2 places not looked at, 0 covered.

Places that use what changed
- billing/export.py:5  return {"id": order["id"], "net_eur": money.net_price(order["gross"])}
  net_price() in billing/money.py has a new body. It relies on what the old code did.
  Seen: never opened, and no search showed this line.
- billing/invoice.py:5  return f"{name}: {net_price(gross):.2f} EUR"
  net_price() in billing/money.py has a new body. It relies on what the old code did.
  Seen: never opened, and no search showed this line.

This tool cannot see: calls through getattr, a variable or a framework, other projects that use this one, and files changed by a script or by commands such as mv, rm and git checkout.
```

The second place now fails with a TypeError for a negative amount.

## Start

```bash
pip install git+https://github.com/hyeonjoong/gyeolgeun
```

In the folder where the session was started:

```bash
gyeolgeun check --last
```

`gyeolgeun check SESSION` takes a session file or the start of a session id. `--json` and `--markdown` change the form. The exit code is 0 when nothing is missing, 1 when something is, and 2 when the session cannot be read.

To have Claude Code told about unopened callers before it finishes, print the hook and copy it into `.claude/settings.local.json`:

```bash
gyeolgeun hook --settings
```

The hook names at most three callers at a time and each one once per session. It names only callers it is sure of, not the "maybe" ones. It gives up without a word after 5 seconds, which can happen when many hundreds of files mention a changed name, and it says nothing when an error occurs. It keeps the list of callers it has named in `~/.cache/gyeolgeun`.

## What it lists

| group | listed when |
|---|---|
| callers | a file uses a changed or removed function, method, class, constant, setting or data file, and that line was never shown |
| unread part | an edit uses a name defined in a part of the same file that had not been shown before the edit |
| other implementations | a method got new parameters, and a related class has its own version that was never shown |
| tests | a test uses the changed code and was neither read nor run after the change |
| documents and settings | a file mentions a name that was removed or got new parameters or a new value |

A place counts as covered, and is listed under "Covered" with the reason, when

- the line was in the output of a read, a search or a shell command. A search that only listed file names does not count.
- for callers and other implementations: a test file that imports the caller's file passed after the last change to the changed file. Tests of the changed function alone do not cover its callers. A run with `-k` or of a single test does not count.
- a subagent saw it. This is stated, because the main session did not see it.

Changes to comments, docstrings and annotations are not changes here. New functions are not listed, because nothing used them before.

## How it works

Python files are parsed. Imports, aliases, relative imports and names passed on by a package are followed to the file that defines them. For a call, the tool checks whether it still fits the new parameters and puts the ones that do not first. Methods are matched by name and marked "maybe" unless the class is clear from the code. For very common method names such as `run` or `get`, uses on objects of unknown class are left out and counted in a note. Python files that cannot be parsed are named in a note.

Other languages are not parsed. Definitions are found by the look of the line and uses by whole-word search. These results carry "matched by word search".

The text before the change comes from the session file. The rest of the project is read as it is now. The project is the git repository around the changed file, or else the nearest folder with a file such as pyproject.toml or package.json, or else the folder of the session. Nothing is sent anywhere, no project code is run, and no model is used.

## What was tested

- 69 automated tests on invented projects and session files with answers written by hand. They include sessions that must give nothing: everything read, callers shown by a search, an edit that was undone, a changed docstring, a new function.
- 14 further invented ordinary sessions, written in review before the rules were read. On the first run 13 gave an empty list. One listed two callers: the body of a function had changed, its own tests had passed, and two files that call it had not been opened. That is what the tool is meant to list, but in such a session it can be noise. Probes in the same review did find false alarms, now fixed: a new version of a dependency in package.json, a keyword argument with the name of a changed setting, and a loose file in a folder that is no project.
- 18 short runs with Claude Haiku on an invented project with two callers in other files. The callers were not mentioned in the prompt. The agent could read, search and edit, but not run code.

| task | hook | runs | callers never looked at | outcome |
|---|---|---|---|---|
| return None for negative amounts | no | 4 | in 4 | the invoice line fails with a TypeError in 4 |
| the same | yes | 4 | in 0 | the invoice line refuses negative amounts with a clear message in 4 |
| return cents instead of euros | no | 5 | in 0 | 2 invoices show 1000.00 instead of 10.00 |
| the same | yes | 5 | in 0 | 1 invoice shows 1000.00 instead of 10.00 |

The cents task was tried first. There the agent looked for callers by itself, so the hook had nothing to say, and the other task was added afterwards because its effect on callers is less obvious. Three of the ten cents runs saw the callers and left them as they were. The tool does not report that, because the lines had been seen. The hook also roughly doubled the cost of the None task, from 0.0012 to 0.0025 dollars per run. This is one small project and one model, and it says nothing about how often this happens in real work.

## Limits

- Seen is not understood. The tool reports what was never shown, not whether the agent drew the right conclusion.
- It cannot tell a harmless new body from a harmful one. A refactoring without a test run lists all unopened callers.
- Lines are compared by their text. If a file has the same line twice and one was shown, both count as seen.
- What was shown before a compaction still counts as seen.
- "Nothing was missed that this tool can find" is not proof. Calls through `getattr`, dependency injection or a variable that holds the function are not found, nor are other projects that use this one. Every report with a changed name ends with a line that says so.
- Shell commands that edit files are included only when the session file records the difference. Otherwise a note counts the `sed -i` and `perl -i` commands. Files changed by `mv`, `rm`, `git checkout`, a redirect or a script are not noticed.
- Keys in package.json, pyproject.toml, Cargo.toml and composer.json are not compared.
- If the project was changed after the session, the report describes the project as it is now.
- At most 5,000 files of up to 1 MB are searched. Folders such as node_modules, build and those that start with a dot are left out.
- The format of session files is not a public interface and can change.

## Related tools

[code-review-graph](https://github.com/tirth8205/code-review-graph), [gortex](https://github.com/zzet/gortex) and [SocratiCode](https://github.com/giancarloerra/SocratiCode) build a graph of a project and can say what a change affects. They cover more languages and larger projects, and an agent can ask them before it edits. A short search found none that compares the affected places with what a session had already looked at, which is the only thing gyeolgeun adds.

## Development

```bash
pip install -e ".[test]"
pytest -n 2
```

MIT license.
