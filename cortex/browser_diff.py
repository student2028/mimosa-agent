import difflib

def diff_snapshots(before: str, after: str) -> dict:
    """
    Computes a line-by-line diff of two DOM text snapshots using difflib.
    Returns a unified-like diff string, with counts.
    
    Args:
        before: The previous DOM snapshot text.
        after: The current DOM snapshot text.
        
    Returns:
        dict: {
            "changed": bool,
            "additions": int,
            "removals": int,
            "unchanged": int,
            "diff": str
        }
    """
    before_lines = before.splitlines() if before else []
    after_lines = after.splitlines() if after else []
    
    # We use ndiff rather than unified_diff because ndiff gives a nice clean + and - per line
    # without context headers (@@ -1,3 +1,3 @@), which makes it easier for LLMs to read.
    differ = difflib.Differ()
    diff_generator = differ.compare(before_lines, after_lines)
    
    diff_tuples: list[tuple[str, str]] = []
    additions = 0
    removals = 0
    unchanged = 0
    
    for line in diff_generator:
        # difflib.Differ uses '? ' for intraline differences which we ignore for pure line-level diffs
        if line.startswith('? '):
            continue
            
        marker = line[:2]
        content = line[2:]
        
        if marker == '+ ':
            additions += 1
            diff_tuples.append((marker, content))
        elif marker == '- ':
            removals += 1
            diff_tuples.append((marker, content))
        elif marker == '  ':
            unchanged += 1
            diff_tuples.append((marker, content))
            
    # Post-process to fold unchanged streaks > 6 lines
    folded_lines = []
    i = 0
    while i < len(diff_tuples):
        if diff_tuples[i][0] == '  ':
            # Count the streak
            j = i
            while j < len(diff_tuples) and diff_tuples[j][0] == '  ':
                j += 1
            streak = j - i
            if streak > 6:
                # Keep 3 lines at the start, 3 at the end
                for k in range(3):
                    folded_lines.append(f"  {diff_tuples[i+k][1]}")
                folded_lines.append(f"  ... ({streak - 6} lines skipped) ...")
                for k in range(3, 0, -1):
                    folded_lines.append(f"  {diff_tuples[j-k][1]}")
            else:
                for k in range(i, j):
                    folded_lines.append(f"{diff_tuples[k][0]}{diff_tuples[k][1]}")
            i = j
        else:
            folded_lines.append(f"{diff_tuples[i][0]}{diff_tuples[i][1]}")
            i += 1
            
    is_changed = (additions > 0) or (removals > 0)
    
    return {
        "changed": is_changed,
        "additions": additions,
        "removals": removals,
        "unchanged": unchanged,
        "diff": "\n".join(folded_lines) if is_changed else "  " + "\n  ".join(after_lines)
    }
