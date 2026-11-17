# Release checklist (publish gate)

Nothing is pushed, tagged or posted without the maintainer's decision. No agent does any of it on its
own. This is what the maintainer runs before deciding, in order; any failure stops the release.

1. **Run the full suite** from the checkout root. It must pass with no errors and no warnings:

   ```sh
   python3 -W error::ResourceWarning -m unittest discover -s tests -t .
   ```

2. **Run the leak scan with the private denylist.** Exit 0 is required:

   ```sh
   python3 scripts/leakscan.py --root . --denylist <private-denylist-outside-the-repo>
   ```

   The denylist is a plain text file that lives outside the repository and is never committed
   (`*.denylist` is also git-ignored as a safety net). One term per line; lines starting with `#` are
   comments; matching ignores case. Put in it every private term that must never appear in this public
   repository: company and client names, people's names and user names, e-mail addresses and private
   domains, workspace, board and database names, ids or URLs, internal project names and private paths.
   The scan prints only file, line and rule, never the matched text or the term. Without a denylist it
   still flags secret patterns, Notion URLs with ids and home-directory paths. Exit 1 means findings and
   exit 2 means it could not run (for example, the denylist cannot be read or is not UTF-8): both block
   the release.

   The scan does not read files over 1 MB or binary files; it still exits 0 and prints their count on
   stderr in a line that starts with `skipped:`. Any `skipped:` line blocks the release until each skipped
   file is checked by hand. Files over 1 MB can be listed with
   `find . -path ./.git -prune -o -type f -size +1024k -print`.

3. **Check the Notion connector status.** The Status line of `connectors/notion.md` and the Notion row of
   the README's "What is tested" table must say the same thing: both pending
   (`Status: contract written; manual run by the maintainer pending.`), or both tested with the same real
   date (the line starts `Status: tested manually on YYYY-MM-DD`, then says what was and was not tested).
   Never let one say pending while the other carries a date. `tests/test_release.py` checks they agree. The same rule holds for the real end-to-end run: the README says "not yet recorded" for each real-run scenario
   whose evidence is not in the repository.

4. **Read the whole diff by eye** since the last release (the whole tree for the first one), including
   tests, examples and docs. Automatic scans miss context: a private name spelled differently, a
   screenshot, a pasted log.

5. **Squash the history before the first push (the default).** A push publishes every commit: its tree,
   its message, and its author and committer names and e-mails. The pre-release history holds earlier
   commits that carried a private fragment since removed from the tree, and old test fixture lines the
   scan flagged as false positives. Squashing it into one commit removes both. The maintainer decides;
   nobody rewrites the history without that decision. One way, from the checkout root on a clean tree
   after steps 1 to 4 pass (it keeps the current tree as a single new root commit on a new branch):

   ```sh
   git checkout --orphan release && git commit -m "Initial public release"
   ```

   Then run the identities check below on the new branch. After a squash, only the new `release` branch is
   ever pushed (for example `git push <remote> release:main`), never `git push --all`: the old history is
   what the squash exists to drop, and the old branches still hold it.

   **Alternative: keep the history and check every commit.** Every command below prints only paths,
   rules, commit ids or counts, never a name or a matched term.

   - Each commit's tree; read every finding (`^ in <commit>` follows the findings of that commit):

     ```sh
     for c in $(git rev-list HEAD); do d=$(mktemp -d); git archive "$c" | tar -x -C "$d"
       python3 scripts/leakscan.py --root "$d" --denylist <private-denylist-outside-the-repo> || echo "^ in $c"
       rm -rf "$d"; done
     ```

   - Commit messages; exit 0 required:

     ```sh
     d=$(mktemp -d); git log --format=%B > "$d/messages.txt"
     python3 scripts/leakscan.py --root "$d" --denylist <private-denylist-outside-the-repo>; echo "exit $?"; rm -rf "$d"
     ```

   - Identities (also after a squash). Substitute the one identity you intend to publish, exactly as
     `Name <e-mail>`. The command prints how many other author or committer identities the history
     holds; 0 is required (grep then exits 1, which is expected):

     ```sh
     git log --format='%an <%ae>%n%cn <%ce>' | sort -u | grep -cvxF '<identity to publish>'
     ```

6. **Only then push**, and only if the maintainer decides to. After a squash, push only the new branch
   (`git push <remote> release:main`), never `git push --all` or any old branch.
