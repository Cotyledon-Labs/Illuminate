# Branches, checks and releases

For maintainers of [Cotyledon-Labs/Illuminate](https://github.com/Cotyledon-Labs/Illuminate). You need admin rights on the repository. The commands use the [GitHub CLI](https://cli.github.com) (`gh`).

## Branches

- `main` holds the newest release. The install command in the README clones it.
- `dev` holds the work for the next version.

Work goes from a branch of its own into `dev`, through a pull request. The pull request needs a green "CI passed" and the approval of a code owner. [CODEOWNERS](../.github/CODEOWNERS) names the code owners.

Organization owners need no approval. They still need a pull request and a green "CI passed", and they cannot push to `dev` directly. Only the Release workflow does that, to raise the version.

Nobody can merge or push into `main`. Only the Release workflow changes it: it moves `main` forward to the commit that it tested.

## Checks

| Workflow | When it runs | What it does |
| --- | --- | --- |
| [ci.yml](../.github/workflows/ci.yml) | Each pull request, and each push to `dev` or `main` | Tests and coverage gates on Python 3.9 and 3.12 and on Node 22. Checks the shell scripts and the workflows. Sets up Illuminate in Docker and opens the dashboard. |
| [nightly.yml](../.github/workflows/nightly.yml) | Each night at 07:17 UTC, or by hand | The checks of `ci.yml` on `main` and on `dev`, with Python 3.9 to 3.14 and Node 22 and 24. Also builds the image without a cache. |
| [release.yml](../.github/workflows/release.yml) | By hand | Raises the version, runs the same full checks on `dev` with that version, then makes the release. |

The job "CI passed" succeeds only when every other job of `ci.yml` succeeds. The branch rules require that one job.

GitHub disables the nightly run of a public repository after 60 days without activity. To start it again, open the workflow on the **Actions** tab and enable it.

To run the Docker check on your computer, run `scripts/smoke_test.sh`. It stops if a container named `illuminate` exists. It builds the image under the current version's name, so it replaces a local image of that version.

## Make a release

A release is a tag with release notes. It has no files of its own. The workflow raises the version for you, so you do not need a pull request for it.

1. Choose which part of the version to raise. From `1.2.3`, `patch` gives `1.2.4`, `minor` gives `1.3.0` and `major` gives `2.0.0`.
2. Start the release from `dev`:

   ```sh
   gh workflow run release.yml -R Cotyledon-Labs/Illuminate --ref dev -f part=patch
   ```

   You can also start it on the **Actions** tab. Choose **Release**, then **Run workflow**. Choose the branch `dev` and the part.

3. When the checks are green, the run waits for your approval. The page of the run shows the new version. Open the run and approve it.

Before the checks, the workflow commits the new version to a temporary branch, for example `release/v1.2.4`. The checks test that commit. After your approval, the workflow moves `dev` and `main` to it together, and creates the tag and the release. GitHub writes the release notes from the merged pull requests, and you can edit them on the release page. The workflow deletes the temporary branch at the end, also when the checks fail or you reject the release.

The workflow stops before the checks in these cases:

- It does not run from `dev`.
- The new version is released already.
- `main` holds commits that `dev` does not have.

Do not merge into `dev` while a release runs. If `dev` changes, the push fails after your approval and neither branch moves. Start a new release then.

If the push fails for another reason, for example a branch rule, neither branch moves either. Correct the cause, then choose **Re-run failed jobs** on the page of the run and approve it again. The temporary branch is gone by then, but the run still has its commit.

If the push succeeds but the step that creates the release fails, `dev` holds the new version without a tag. Run the failed job again before you merge anything into `dev`. A new release would skip that version.

The last step clones the new tag and sets it up without starting it. If only that step fails, the release exists already.

## Branch rules

The files in [.github/rulesets/](../.github/rulesets/) hold the rules for `main`, `dev` and the version tags. GitHub does not read these files by itself. After you edit one, change the rule on GitHub too.

The Release workflow pushes to `dev` and `main` with a deploy key. The rules for both branches let every deploy key with write access push, so do not add another one.
