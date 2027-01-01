the whole concept of operations here is the simplest thing can become the most complex and the complex thing can be split into simpler things.  a primitive is Now but a Versioned primitive has a history, if desired.  need more than one version?  branching provides additional management.  need to track content?  you have a file, then a verioned file, then a branched file, then dependency information on what the file provides, what it requires.  need to track work and attach a designed purpose to a file or a change?  add Issues.  need to prove worth?  add test data, other test or release events?  connect the dependency and purpose data into one instance and attach events and state to it.  this is the Vision behind these tools.  the next piece will be an explicit tool to manage the domain equation(<parts>=<states>) and be able to assign a quality to the smallest parts of each one and approach actual reliability.  files are a simple way to move and trade these 


# Domains.  
I've added domains: a project is now described by a set of named domains, each with a value, and ff config turns any revision into a list of equations like numpy=1.26.4. All 251 tests pass, 21 of them new, and the example still runs.

The four kinds of domain

kind	what it is	its value
folder	a path in the work tree	computed: the content hash of the files under it
submodule	a nested ff repository at a path	the commit it's pinned to
external	a dependency, with an optional source like pypi	the version, e.g. 1.26.4
meta	project metadata or anything else	any JSON
A configuration is the set of equations for a revision (the work tree, the index, or any commit). It has its own id that depends only on the equations, so the same equations always give the same id however you got there. ff config --json prints the project as the dict of domains and values you described.

Commands


ff domain add project meta --value '{"name": "demo", "version": "0.1.0"}'
ff domain add src folder --path src
ff domain add numpy external --source pypi --value 1.26.4
ff domain add lib submodule --path vendor/lib && ff domain pin lib
ff domain                    # list
ff domain set|rm NAME ...
ff config [REV] [--json]
Design choices to check, since later work builds on them:

Folder values are computed, not stored. A folder's value is the hash of its files, so it can't drift from the files. In testing, editing docs changed only docs and the configuration id.
Declarations live in a tracked file, domains.jsonl, with one JSON object per line. One dict-shaped JSON file would break when concurrent edits merge line by line. This way, edits to different domains merge cleanly. Two people setting the same domain shows up as a visible conflict (numpy=1.26.5 | 2.0.0) until ff domain set picks one, instead of quietly choosing a winner.
Domain edits only change the file. You commit them like any other edit. They're journaled, so ff undo works on them.
Submodules work like git's:
The parent now skips any nested repository's files.
ff config notes when a submodule has moved off its pin or is missing.
The pin is only the commit id. Nothing fetches or clones the submodule yet.
The project's metadata is just a meta domain (project). I didn't make it built in or create it automatically.
Not done yet: pedigree and dependency tracking. Every value is already a hash or a pinned version, so a pedigree can later record where each equation came from. Folder values could use the change history and blame we already have. Externals are only declared: nothing checks that numpy=1.26.4 is what's actually installed.

ff config is the project configuration, not the repository's own settings in .ff/config.json. If that name will be confusing, it's easy to rename.
------------------------
Binary files are expensive. A 10 MB binary takes about 650 MB of memory and grows to a 107 MB repository. Binaries are stored as base64 inside every change, and each rewrite is stored whole.
Large text costs about 16× its size in memory. At that rate, --preset full with a 500 MB text file would need roughly 8 GB of RAM. Try standard or --large-size 100MB before running full.
To compare after a refactor:


python benchmarks/run.py --preset quick --label after
python benchmarks/compare.py benchmarks/reports/<baseline>.json benchmarks/reports/<after>.json
Nothing is committed. The baseline report is in benchmarks/reports/ so you can commit it alongside the suite.
-----------------------

plug in architecture
second, i would like to make this a plug in architecture.  i want others to be able to add commands that use the internal tools.  where possible refactor
issue tracker.  

------
all projects use <base>/workspace/<project>/<run_hash>/ for data.  get rid of cc-copy, ff_plauygorund, runs, etc.

I want to record the task and/or directions for the different parts of the project.  
Pedigree- use pedigree work on input output.  visualization, is it doing what i want? 
user defined pedigree states, user defined 
draft/developmental/integrated/verified/validated.
star_seed
-stretch liminal space so the horizon has far distant hills, generate fewer points firth out, 

---------------
## Parts -incomplete skip for now
-- 
Conflux, configuration tracking vi Version Controlled Dependency tracking.  domains
ff, version tracking, instance and history
Quality, Pedigree is does it work + does it fulfill the requirements.  
Verified == it works
Validated means it does what it is required to do.  
Validated = Verified + Requirements(Results_match)

Version - instance, what it is
Requires - dependencies on the object
Provides - depenencies the object provides
