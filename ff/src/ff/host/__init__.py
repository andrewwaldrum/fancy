"""The host: what any command-line tool here needs, without what the tool
is about. ff is the first tool on it; ii and pedigree are next.

    command    Command: one action, its options, its result's lines, what
               it takes piped; results and lines
    modes      output modes (human, the tool's own, json, script), the
               mode variable and --outmode; JSON errors
    piped      a command's items read from stdin
    registry   plugins from four scopes: core, builtin, user, project
    complete   shell completion, from each command's own parser
    tool       Tool (what a tool brings) and run_tool (its main)

A tool is a `Tool`: its name, its built-in plugin modules, how to find
where a command runs (ff: the repository), and how a command runs there
(ff: locked and journaled). Everything else is the same for every tool.
"""
