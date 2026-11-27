# Make command reference

Salabret and the independent Pantena checkout use the same English help
layout. Makefile annotations supply the descriptions, primary parameters and
command details; reading help does not start services, download data or create
workspaces.

```bash
make
make help
make help SECTION=projects
make help COMMAND=export
make help-all
```

The overview groups commands by workflow. Wide terminals show **TARGET**,
**PARAMETERS** and **DESCRIPTION** columns. Below 105 columns, descriptions
wrap into a two-column layout with parameters underneath. `COLUMNS` controls
the width; non-interactive output defaults to 120 columns.

`COMMAND=<target>` shows usage, defaults, inputs, outputs and the Makefile
location. `SECTION=<key>` restricts the catalog to the key shown in brackets.
`help-all` includes advanced commands, cleanup operations and compatibility
aliases. Square brackets mark optional parameters; the command detail lists
the full set of arguments and alternatives.

## Highlighting

Section headings are bold cyan, commands cyan and parameters yellow. Automatic
color is enabled on a terminal, with plain output when redirected. The plain
layout retains its headings and aligned columns.

```bash
make help COLOR=always
make help COLOR=never
NO_COLOR=1 make help
COLUMNS=80 make help
```

`COLOR=auto` is the default. `FORCE_COLOR=1` enables automatic color in a pipe;
`NO_COLOR` disables automatic coloring. Explicit `COLOR=always` takes precedence.

## Accessing data acquisition from Salabret

These targets are available from the Salabret repository root:

```bash
make map-sources
make map-sources PROVIDER=ign PRODUCT=pnoa-anual ACCESS=wms
make acquisition-help
make acquisition-help COMMAND=download
make acquisition-help SECTION=downloads
```

They delegate to [Pantena](https://github.com/benizar/pantena). The default is
`../pantena`, a sibling checkout. Clone the private repository with an authorized
GitHub account, or select another location with `ACQUISITION_DIR`:

```bash
git clone git@github.com:benizar/pantena.git ../pantena
make map-sources ACQUISITION_DIR=/path/to/pantena
make acquisition-help ACQUISITION_DIR=/path/to/pantena
```

The checkout must already exist. A missing checkout produces an actionable
message containing `ACQUISITION_DIR`; the bridge does not clone or install it.
Filters passed on the command line are forwarded to the selected checkout.
`map-sources` reads its local catalog without Docker or network access; it uses
the acquisition tool's local Python, Click and PyYAML dependencies.

Inside that checkout, use its own Makefile:

```bash
make help SECTION=catalog
make help SECTION=downloads
make help COMMAND=download
make help-all SECTION=development
```

## Maintaining help

Both repositories ship their own `scripts/make_help.awk`, so acquisition remains
standalone. Keep the renderers synchronized when changing the common layout.
Use these English annotations immediately above target definitions:

```make
##@ Project portability [portability]
## Package project data, caches, results and review decisions.
##: PROJECT=<slug>
##> Usage: make export PROJECT=my-project [ARCHIVE=project.salabret.zip].
##> Outputs: a portable archive including local VRT dependencies.
export: project-export
```

`##!` marks an advanced command. `##:` supplies the compact parameter column;
`##>` holds detailed usage. Help navigation and section ordering are configured
by each Makefile; the renderer contains no project-specific command inventory.
