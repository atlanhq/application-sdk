# Pull Request Guidelines

To ensure a smooth and efficient process for raising and merging pull requests (PRs), please adhere to the following guidelines:

## 1. Keep Pull Requests Small

- **Limit the Size**: Aim for a maximum of **200-400 lines of code (LOC)** per PR, with an ideal target of **less than 50 LOC**. This facilitates easier reviews and reduces the likelihood of introducing bugs.
- **Focus on Specific Changes**: Each PR should address a single purpose or feature to maintain clarity and focus.

## 2. Write Clear Commit Messages

- **Follow Conventional Commits**: Format commit messages and PR titles as `type(scope): description`, for example `feat(auth): add OAuth2 authentication flow`. The allowed types, scopes and rules are in [`docs/standards/commits.md`](docs/standards/commits.md); this page does not repeat them. The format drives automated versioning and changelog generation.
- **Sign Off Your Commits (outside contributors)**: If you are not a member of the Atlan organisation, sign off every commit. See [Sign off your commits (DCO)](#sign-off-your-commits-dco) below.

## 3. Review Your Own Code First

- **Self-Review**: Before submitting a PR, review your own code to catch any errors or typos. This step ensures that the initial submission is as polished as possible.

## 4. Include Tests

- **Testing Requirements**: All PRs must include relevant unit tests to verify the functionality of the new code. This practice helps maintain code integrity and reduces future debugging efforts.
- **Integration Tests**: If your PR changes how the SDK talks to Temporal, Dapr or object storage, update the integration tests under `tests/integration/` as well. How to run each tier is in [`docs/agents/dev-commands.md`](docs/agents/dev-commands.md#testing); what you need installed is in [`docs/standards/setup.md`](docs/standards/setup.md).

## 5. Use Draft Pull Requests

- **Early Feedback**: Utilize the draft pull request feature to solicit early feedback from teammates before marking it as ready for review. This can help identify potential issues early in the process.

## 6. Implement Branch Protection Rules

- **Approval Requirements**: At least two team members need to approve a PR before it can be merged. This ensures that all changes are reviewed by a peer, enhancing code quality.

## 7. Communicate Effectively

- **Notify Reviewers**: After submitting a PR, proactively notify team members to encourage timely reviews. Regular communication helps prevent delays in the review process.

## 8. Code Review Norms

To cut through ambiguity in code review comments, please adopt the following notation:

- **BLOCKER**: Must be addressed before this PR can be merged.

  - Example: “BLOCKER: this API is not available on mobile browsers and will cause the phone to implode”

- **FAST-FOLLOW**: Should be addressed, but optionally via a follow-up PR.

  - Example: “FAST-FOLLOW: We really shouldn’t have this business logic in a controller action - please pull it out into a domain class”

- **NIT**: Feedback that is optional; an opportunity for discussion on team norms.
  - Example: “NIT: I would probably have pulled this out into a little helper function”

By adhering to these guidelines, we can improve our pull request processes, leading to better collaboration, higher code quality, and increased efficiency in our software development efforts.

## Sign off your commits (DCO)

If you are not a member of the Atlan organisation, every commit in your PR must be signed off. A sign-off is a line at the end of the commit message:

```text
Signed-off-by: Jane Doe <jane@example.com>
```

By adding it, you certify the [Developer Certificate of Origin](https://developercertificate.org/): that you wrote the change, or otherwise have the right to submit it under this project's licence. The `DCO sign-off` check runs inside the required `SDK Gate` check. It fails, and so the PR cannot merge, when one of your commits in it has no sign-off whose email matches the commit's author email.

What the check does not look at:

- **PRs opened by an Atlan organisation member, a repository collaborator, or a bot, and PRs from a branch in this repository rather than a fork.** These pass without their commits being read.
- **Commits in your PR that someone else wrote**, when that person is a bot or has write access to this repository. A maintainer's fix pushed onto your branch is one example. Every other commit is checked, including one whose author email isn't linked to any GitHub account.

A sign-off is plain text in the commit message. It is not a GPG or SSH commit signature. You don't need a signing key, and a signed commit without the `Signed-off-by:` line still fails the check.

### Set it up once

1. Set the name and email Git uses for your commits:

   ```bash
   git config --global user.name "Jane Doe"
   git config --global user.email "jane@example.com"
   ```

   The sign-off email must be the commit's author email; the check compares them, ignoring case. Git fills both from `user.email`, so they match as long as you don't override one of them. If you use GitHub's private `…@users.noreply.github.com` address, set that address here.

2. Sign off each commit by adding `-s`:

   ```bash
   git commit -s -m "fix(io): close the reader on error"
   ```

### Sign off automatically (optional)

Git has no setting that makes `git commit` sign off by default. (`format.signOff` only affects `git format-patch`.) Pick one of these instead:

- **Your editor.** In VS Code, set `"git.alwaysSignOff": true`. In JetBrains IDEs, tick **Sign-off commit** in the commit dialog's options; it stays ticked.
- **A Git hook in your clone.** It adds a sign-off to every commit that doesn't already have one, including commits made by tools:

  ```bash
  hook="$(git rev-parse --git-path hooks)/prepare-commit-msg"
  cat > "$hook" <<'EOF'
  #!/bin/sh
  git interpret-trailers --in-place --if-exists doNothing \
    --trailer "Signed-off-by: $(git config user.name) <$(git config user.email)>" "$1"
  EOF
  chmod +x "$hook"
  ```

- **An alias.** Run `git config --global alias.cs "commit -s"`, then commit with `git cs`.

### Check your commits before pushing

```bash
git fetch https://github.com/atlanhq/application-sdk.git main
git log --format='%h %ae%n  %(trailers:key=Signed-off-by,valueonly)' FETCH_HEAD..HEAD
```

Each commit should show a sign-off with the same email as its author.

### Fix a PR that failed the check

The check's job summary lists the commits that failed. Both fixes below rewrite every commit on your branch since it left `main`, so first fetch `main` from this repository. The `git merge-base` in each command finds that starting point, even when your branch contains merge commits:

```bash
git fetch https://github.com/atlanhq/application-sdk.git main
```

- **Sign-off missing:** add one to every commit on your branch, then force-push:

  ```bash
  git rebase --signoff "$(git merge-base HEAD FETCH_HEAD)"
  git push --force-with-lease
  ```

  For only the last commit, `git commit --amend --signoff --no-edit` does the same.

- **Sign-off email doesn't match the author email:** set `user.email` to the address you want (step 1 above), then re-author and sign off every commit:

  ```bash
  git rebase --exec "git commit --amend --no-edit --reset-author --signoff" "$(git merge-base HEAD FETCH_HEAD)"
  git push --force-with-lease
  ```

A rebase replays merge commits as ordinary commits, so your branch ends up with a straight history. The check runs again on the push.
