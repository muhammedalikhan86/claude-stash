"""Resolve the mechanical part of doc merge conflicts (plugin-orchestrator-hub, used by workers too).

usage:
    python -I doc_conflicts.py [--write] [--main-side theirs|ours] <conflicted file> ...

For a merge of main into a worker branch, "theirs" is main (the default). For the hub merging a worker
into main, pass --main-side ours.

Each conflict hunk (<<<<<<< / ======= / >>>>>>>, with or without a ||||||| base part) is sorted:

  APPEND   both sides only add table rows, list items or blank lines (a changelog, a history table, a
           log): resolved as main's lines first, then the branch's lines, identical lines kept once.
  VERSION  after that union, a version token (v356, 1.29.0) appears on both sides: the branch's entries
           must be renumbered after main's (next number, and every pointer to it moved, e.g. a
           `> Version:` header, a PMBook pointer, a changelog heading). Reported with the numbers; never
           renumbered by this script, because only the author knows every pointer.
  OTHER    anything else (prose, a header line, a changed row): left in place and reported.

Without --write it only reports. With --write it rewrites each file with the APPEND hunks resolved and
leaves the rest marked. Exit 0 when nothing but APPEND was found, else 1. Never runs `git add`.
"""
import re
import sys

ROW = re.compile(r'^\s*(\||[-*+] |\d+[.)] |$)')
VERSION = re.compile(r'\bv\d+(?:\.\d+)*\b|\b\d+\.\d+\.\d+\b')


def hunks(lines):
    """Yield (start, end, ours, theirs) line ranges; end is the index of the >>>>>>> line."""
    i = 0
    while i < len(lines):
        if lines[i].startswith('<<<<<<< '):
            start, ours, theirs, part = i, [], [], 'ours'
            i += 1
            while i < len(lines) and not lines[i].startswith('>>>>>>> '):
                l = lines[i]
                if l.startswith('||||||| '):
                    part = 'base'
                elif l.startswith('=======') and l.rstrip('\r\n') == '=======':
                    part = 'theirs'
                elif part == 'ours':
                    ours.append(l)
                elif part == 'theirs':
                    theirs.append(l)
                i += 1
            yield start, i, ours, theirs
        i += 1


def main():
    a = sys.argv[1:]
    write = '--write' in a
    main_side = 'theirs'
    if '--main-side' in a:
        main_side = a[a.index('--main-side') + 1]
        a = [x for j, x in enumerate(a) if x != '--main-side' and (j == 0 or a[j - 1] != '--main-side')]
    files = [x for x in a if x != '--write']
    if not files or main_side not in ('ours', 'theirs'):
        sys.exit(__doc__)
    left = 0
    for path in files:
        with open(path, encoding='utf-8', newline='') as f:
            lines = f.read().splitlines(keepends=True)
        out, last, n = [], 0, 0
        for start, end, ours, theirs in hunks(lines):
            n += 1
            main_l, branch_l = (theirs, ours) if main_side == 'theirs' else (ours, theirs)
            out += lines[last:start]
            last = end + 1
            if all(ROW.match(l) for l in ours + theirs):
                seen, merged = set(), []
                for l in main_l + branch_l:
                    if l.strip() and l in seen:
                        continue
                    seen.add(l)
                    merged.append(l)
                both = set(VERSION.findall(''.join(main_l))) & set(VERSION.findall(''.join(branch_l)))
                if both:
                    print(f'VERSION  {path}:{start + 1}: {", ".join(sorted(both))} on both sides; keep both, '
                          'renumber the branch entries after main and move every pointer to them')
                    left += 1
                    out += lines[start:end + 1]  # left marked: git keeps the file conflicted until a person fixes it
                else:
                    print(f'APPEND   {path}:{start + 1}: {len(main_l)} main + {len(branch_l)} branch line(s) kept')
                    out += merged
            else:
                print(f'OTHER    {path}:{start + 1}: not rows only; resolve by hand')
                left += 1
                out += lines[start:end + 1]
        out += lines[last:]
        if not n:
            print(f'clean    {path}: no conflict markers')
        elif write:
            with open(path, 'w', encoding='utf-8', newline='') as f:
                f.write(''.join(out))
    print(f'{left} hunk(s) need a person' + ('' if write else ' (report only; --write resolves the APPEND ones)'))
    sys.exit(1 if left else 0)


if __name__ == '__main__':
    main()
