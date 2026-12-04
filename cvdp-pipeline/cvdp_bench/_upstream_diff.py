# Vendored from NVIDIA's CVDP benchmark runner, src/merge_in_memory.py at
# https://github.com/NVlabs/cvdp_benchmark commit a9f7de35e075039507658e890fad7bae98df6c62.
# Kept verbatim (minus diff_make/diff_apply_bulk) so reference solutions are reconstructed exactly the
# way the official runner reconstructs them in golden mode, including its lenient handling of context
# lines. Do not "fix" it without re-checking upstream.
#
# SPDX-FileCopyrightText: Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

def manual_splitlines(text):
    """Since str.splitlines() removes \\r's from the text as well as \\n's
    (in one fell swoop), use a manual method to split up the lines.
    NOTE: If lines are split with something other than \\n, this method
    will not function properly!
    """
    return text.split('\n')


def diff_apply(text, diff_text, reverse=False):
    """Apply a single diff to a text. If reverse is set, apply it oppositely."""
    diff_lines = manual_splitlines(diff_text)
    text_lines = manual_splitlines(text)
    text_patched = text_lines

    # Iterate through diff sections
    i = 0

    for line in diff_lines:
        i += 1

        if line.startswith('@'):
            old_info, new_info = get_info_from_diff_info_line(line)
            i = int(new_info[0]) - 1

        elif line.startswith('---') or line.startswith('+++'):
            pass

        elif line.startswith('\\'):
            i -= 1  # Meta-line (e.g. "\ No newline at end of file"); undo unconditional i += 1

        elif line.startswith('-'):

            if not reverse:
                # Delete the line.
                if i > 0 and i-1 < len(text_patched):
                    del text_patched[i-1]
                    i -= 1
                else:
                    print(f"Warning: Cannot delete line at index {i-1}, out of range (max: {len(text_patched)-1})")
            else:
                # Add in a new line.
                line = line[1:]
                if i > 0 and i-1 <= len(text_patched):
                    text_patched.insert(i-1, line)
                else:
                    print(f"Warning: Cannot insert line at index {i-1}, out of range (max: {len(text_patched)})")

        elif line.startswith('+'):

            if not reverse:
                # Add in a new line.
                line = line[1:]
                if i > 0 and i-1 <= len(text_patched):
                    text_patched.insert(i-1, line)
                else:
                    print(f"Warning: Cannot insert line at index {i-1}, out of range (max: {len(text_patched)})")
            else:
                # Delete the line.
                if i > 0 and i-1 < len(text_patched):
                    del text_patched[i-1]
                    i -= 1
                else:
                    print(f"Warning: Cannot delete line at index {i-1}, out of range (max: {len(text_patched)-1})")

    text_patched = '\n'.join(text_patched)
    return text_patched

def get_info_from_diff_info_line(line):
    """Returns the information from a line if it it is a line that provides line info.
    NOTE: This function falls apart if called on any other type of line.
    """
    line = line.replace('-', '')
    line = line.replace('+', '')
    line = line.strip('@')
    line = line.strip()
    line = line.split(" @")

    # Detect ndiff
    ndiff = len(line)
    line = line[0]

    #print line
    old_info, new_info = line.split(' ')
    old_info = old_info.split(',')
    new_info = new_info.split(',')
    #print line
    return old_info, new_info