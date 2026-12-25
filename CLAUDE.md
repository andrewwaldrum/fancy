# General guideline:
- Prefer functions and named data types
- Use clear functional style with simple composable function where appropriate.  
- Name things with some specificity, subject_verb_object.  if a method then verb_object where appropriate.     
- Focus on clean architecture with few options.  Classes are cheap, understanding is not.  
- Let complexity be a composable dimension not an integral feature.     

## Testing
- Test all edge cases, mins, maxes, malformed input, exceptions.
- Test perfomance.  slower is not a failure but should be known.
- for larger systems create integration testing of non-trivial size. 

## Python:
- prefer functions over classes.
- prefer named types over primitives.  
- Favor dataclasses and type hints where appropriate. 
- In function(where appropriate) have an option to give a list or a single value and creating a list from the value.  
- Favor named types for clarity over primitives.  
- Use region, endregion to delineate logical code groups.   
## Bash style
- Avoid options where possible. 
- The perfect script takes one or many inputs via arguments or piped input.  
- Use ez and ez_arg to leverage a single process function.
- Make tools that do simple things as their own scripts and compose.

### File layout
- Script names are snake_case with no `.sh` extension (e.g. `git_add`, `git_modified`).
- Right after the shebang, write a header comment:
  - Line 1: `# <name> - <one-line description ending in a period>.`
  - Then a bare `#` line.

### Functions
- Declare them as `function name()`. Use both the `function` keyword and the `()`.
- Put the opening brace `{` on its own line, under the `f` of `function`. Put the closing `}` on its own line too.
- Function names are snake_case and start with the script's name (e.g. `git_add_file` in `git_add`).

### Variables
- Declare every variable inside a function with `local`.
- Start local variable names with an underscore: `_file`, `_dir`, `_count`.
- Copy positional args into named locals right away: `local _file="$1"`.
- Always double-quote expansions: `"$_file"`, `"$(dirname "$_file")"`.

### Formatting
- Indent with 4 spaces. Never use tabs.
- Put `then` and `do` on the same line: `if [[ ... ]]; then`, `for x in ...; do`.
- Use `[[ ]]` for tests, never `[ ]` or `test`.
- When a command chain with `&&` is too long for one line, end the line with `&&` and indent the next line 4 more spaces.

### Errors and output
- Check required arguments first, and return early when one is missing.
- Write error messages to stderr, prefixed with the script name in lowercase: `echo "git_add: no file given" >&2`.
- Use `return 1` inside functions and `exit 1` at the top level.
- Keep success messages short and lowercase in the form `verb: thing`, e.g. `echo "added: $_file"`.

### Commands
- Use `--` before file arguments to end option parsing: `git add -- "$_file"`.
- Use `-C <dir>` style flags (e.g. `git -C`) rather than `cd` to change where a command runs.
- Accept input both as arguments and on stdin when that makes sense.
