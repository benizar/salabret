# Self-contained Make help renderer. Annotations: ##@ section [key],
# ## description, ##: parameters, ##> details, ##! advanced description.
# Wrap plain text before styling so ANSI sequences never affect alignment.
function style(text, code) { return color && text != "" ? "\033[" code "m" text "\033[0m" : text }
function repeat(text, count,    result) {
    result = ""
    while (count-- > 0) result = result text
    return result
}
function highlight(text,    count, words, i, word, result, command) {
    count = split(text, words, / /)
    result = ""
    command = 0
    for (i = 1; i <= count; i++) {
        word = words[i]
        if (word == "make" || (command && word ~ /^[a-zA-Z0-9_-]+$/)) {
            command = word == "make"
            word = style(word, "36")
        } else {
            command = 0
            if (word ~ /^[A-Z_][A-Z_0-9]*=/ || word ~ /^\[[A-Z_][A-Z_0-9]*=/) word = style(word, "33")
            else if (word ~ /^(Usage|Required|Optional|Defaults|Inputs|Outputs|Effects|Notes|Parameters|Defined):$/) word = style(word, "1")
        }
        result = result (i > 1 ? " " : "") word
    }
    return result
}
function wrap(text, available, output,    key, count, words, i, line, lines) {
    for (key in output) delete output[key]
    if (text == "") return 0
    count = split(text, words, /[[:space:]]+/)
    line = ""
    lines = 0
    for (i = 1; i <= count; i++) {
        if (line != "" && length(line) + length(words[i]) + 1 > available) {
            output[++lines] = line
            line = ""
        }
        line = line (line == "" ? "" : " ") words[i]
    }
    if (line != "") output[++lines] = line
    return lines
}
function paragraph(text, indent,    lines, count, i) {
    count = wrap(text, width - length(indent), lines)
    for (i = 1; i <= count; i++) print indent highlight(lines[i])
}
function row(target,    args, descriptions_wrapped, args_wrapped, a, d, n, i, command, value, formatted) {
    command = "make " target
    args = parameters[target] == "" ? "-" : parameters[target]
    if (columns == 3) {
        a = wrap(args, argument_width, args_wrapped)
        d = wrap(descriptions[target], description_width, descriptions_wrapped)
        n = a > d ? a : d
        for (i = 1; i <= n; i++) {
            value = i == 1 ? command : ""
            formatted = sprintf("  %s%s  %s%s  %s", style(value, "36"), repeat(" ", target_width - length(value)), \
                style(args_wrapped[i], "33"), repeat(" ", argument_width - length(args_wrapped[i])), highlight(descriptions_wrapped[i]))
            sub(/[[:space:]]+$/, "", formatted)
            print formatted
        }
    } else {
        d = wrap(descriptions[target], width - target_width - 4, descriptions_wrapped)
        for (i = 1; i <= d; i++) {
            value = i == 1 ? command : ""
            printf "  %s%s  %s\n", style(value, "36"), repeat(" ", target_width - length(value)), highlight(descriptions_wrapped[i])
        }
        if (args != "-") paragraph("Parameters: " args, repeat(" ", target_width + 4))
    }
}
function show_target(target,    parts, count, i) {
    print "\n" style("make " target, "1;36")
    paragraph(descriptions[target], "  ")
    if (parameters[target] != "") paragraph("Parameters: " parameters[target], "  ")
    print ""
    count = split(details[target], parts, /\n/)
    for (i = 1; i <= count; i++) if (parts[i] != "") paragraph(parts[i], "  ")
    print "\n  " style("Defined: " files[target], "2")
}
BEGIN {
    width += 0
    if (width < 60) width = 80
    if (width > 160) width = 160
    mode = ENVIRON["HELP_COLOR"]
    if (mode == "") mode = "auto"
    if (mode ~ /^(always|1|yes|true)$/) color = 1
    else if (mode ~ /^(never|0|no|false)$/) color = 0
    else if (mode == "auto") color = !("NO_COLOR" in ENVIRON) && ENVIRON["TERM"] != "dumb" && \
        (ENVIRON["HELP_TTY"] == "1" || (ENVIRON["FORCE_COLOR"] != "" && ENVIRON["FORCE_COLOR"] != "0"))
    else { print "Invalid COLOR: " mode ". Use auto, always or never."; invalid = 1; exit 2 }
    requested = ENVIRON["HELP_COMMAND"]
    section = ENVIRON["HELP_SECTION"]
    all_commands = ENVIRON["HELP_ALL"] == "1"
    target_width = 25
    argument_width = 26
    columns = width >= 105 ? 3 : 2
    description_width = width - target_width - argument_width - 6
    preferred_count = split(ENVIRON["HELP_ORDER"], preferred, /[[:space:]]+/)
    for (p = 1; p <= preferred_count; p++) if (preferred[p] != "") {
        order[++groups] = preferred[p]
        ranked[preferred[p]] = 1
    }
}
FNR == 1 { description = detail = parameter = ""; technical = 0 }
/^##@ / {
    label = substr($0, 5)
    key = label
    sub(/^.*\[/, "", key)
    sub(/\].*$/, "", key)
    sub(/[[:space:]]*\[.*$/, "", label)
    labels[key] = label
    known[key] = 1
    if (!(key in ranked)) { ranked[key] = 1; order[++groups] = key }
    description = detail = parameter = ""; technical = 0
    next
}
/^##! / { description = substr($0, 5); technical = 1; next }
/^##: / { parameter = substr($0, 5); next }
/^##> / { detail = detail (detail == "" ? "" : "\n") substr($0, 5); next }
/^## / { description = description (description == "" ? "" : " ") substr($0, 4); next }
/^[a-zA-Z0-9_-]+:/ {
    if (description != "") {
        target = $0
        sub(/:.*/, "", target)
        if (!(target in descriptions)) {
            targets[key, ++sizes[key]] = target
            descriptions[target] = description
            parameters[target] = parameter
            details[target] = detail
            advanced[target] = technical
            files[target] = FILENAME ":" FNR
        }
    }
}
{ description = detail = parameter = ""; technical = 0 }
END {
    if (invalid) exit 2
    title = ENVIRON["HELP_TITLE"]
    if (title == "") title = "Make command reference"
    print style(title, "1;36")
    print style(ENVIRON["HELP_SUBTITLE"], "2")
    print ""
    paragraph("Usage: make <target> [NAME=value ...]", "")
    if (requested != "") {
        if (!(requested in descriptions)) {
            print "Unknown command: " requested ". See make help-all."
            exit 2
        }
        show_target(requested)
        exit
    }
    if (section != "" && !(section in known)) {
        print "Unknown section: " section ". See make help."
        exit 2
    }
    paragraph("Browse: make help SECTION=<key> | make help COMMAND=<target> | make help-all", "")
    paragraph("Color: COLOR=auto|always|never; NO_COLOR disables automatic color. Help does not execute tasks.", "")
    print ""
    if (columns == 3) printf "  %s%s  %s%s  %s\n", style("TARGET", "1;2"), repeat(" ", target_width - 6), \
        style("PARAMETERS", "1;2"), repeat(" ", argument_width - 10), style("DESCRIPTION", "1;2")
    else printf "  %s%s  %s\n", style("TARGET", "1;2"), repeat(" ", target_width - 6), style("DESCRIPTION", "1;2")
    for (g = 1; g <= groups; g++) {
        key = order[g]
        if (section != "" && section != key) continue
        visible = 0
        for (i = 1; i <= sizes[key]; i++) if (all_commands || !advanced[targets[key, i]]) visible++
        if (!visible) continue
        print "\n" style(toupper(labels[key]) " [" key "]", "1;36")
        for (i = 1; i <= sizes[key]; i++) {
            target = targets[key, i]
            if (all_commands || !advanced[target]) row(target)
        }
    }
    print ""
    paragraph("Use COMMAND=<target> for usage, defaults, inputs and outputs. Advanced tasks: make help-all.", "")
}
