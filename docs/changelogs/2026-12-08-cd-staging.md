# 2026-12-08 — CD to staging: every push to `main` that passes CI deploys the staging Lambda

Plan step D5 (`docs/plan/deployment/neon-database-plan.md`), staging only. Session
2026-12-03 to 2026-12-08 on `main`. Code commit `bd9f979`, the user's own: the user wrote
the workflow and did all AWS and GitHub setup by hand, guided step by step. The docs are
in this entry's commit.

## What changed

**Code (`bd9f979`): `.github/workflows/ci.yml`**, workflow renamed `CI` → `CI/CD`.
- The `push` trigger got `paths-ignore: ["**.md", "docs/**"]`. `pull_request` is unchanged
  (no filter). The `checks` job is unchanged.
- New job **`deploy-staging`**:
  - `needs: checks`;
  - `if: github.event_name == 'push' && github.ref == 'refs/heads/main'`;
  - `runs-on: ubuntu-24.04-arm`, `timeout-minutes: 20`, `environment: staging`;
  - `permissions`: `contents: read`, `id-token: write`;
  - `concurrency`: group `deploy-staging`, `cancel-in-progress: false`;
  - `defaults.run.shell: bash`, so every `run:` step uses
    `bash --noprofile --norc -eo pipefail`;
  - job env: `AWS_REGION`, `ECR_REPOSITORY`, `LAMBDA_FUNCTION`, and `REGISTRY`, which is
    built from the secret `AWS_ACCOUNT_ID`.
- Its steps:
  1. `actions/checkout`, same pin as `checks`, `persist-credentials: false`.
  2. `aws-actions/configure-aws-credentials@dc15517bef6b1d2dbba9c6871a971c61ecfbc08e`
     (v6.3.2):
     - role `ask-my-pdf-staging-github-deploy`;
     - `role-session-name: ask-my-pdf-staging-deploy`;
     - `mask-aws-account-id: true`.
  3. ECR login: `aws ecr get-login-password | docker login --username AWS --password-stdin`.
  4. `TAG` (the first 7 characters of `GITHUB_SHA`) and `IMAGE` (`registry/repo:tag`),
     written to `$GITHUB_ENV`.
  5. `aws ecr describe-images` for that tag, step output `exists`:
     - `true` when found;
     - `false` on `ImageNotFoundException`;
     - any other error prints it and fails the job.
  6. Only if `exists == 'false'`: `docker buildx build --platform linux/arm64
     --provenance=false`, then `docker push`.
  7. `docker run --rm ... "$IMAGE" python manage.py migrate`:
     - the four Neon direct-host secrets are in this step's `env` only;
     - fixed `POSTGRES_PORT=5432`, `POSTGRES_SSLMODE=require`, `POSTGRES_CHANNEL_BINDING=require`;
     - dummy `SECRET_KEY` and `OPENAI_API_KEY`.
  8. `aws lambda update-function-code` with
     `--query '{Status:LastUpdateStatus,CodeSha256:CodeSha256}'`, then
     `aws lambda wait function-updated`.
  9. Smoke test:
     - `curl -s -o /dev/null -w '%{http_code}' --max-time 60` on `<Function URL>/chats/api/`;
     - the step fails unless the status is `200`;
     - the URL comes from a secret in this step's `env` only.

**AWS (console, by the user)**, times from CloudTrail, UTC:
- **2026-12-06, 14:29–15:22: leftovers from another project deleted.**
  - Role `GitHubOIDCRole`, which had `social-media-ecr-push-policy` and the AWS-managed
    `AmazonSSMFullAccess` attached.
  - The old GitHub OIDC provider.
  - IAM user `GithubUser` and its long-lived access key.
  - Policies `social-media-ecr-push-policy` and `social-media-ecr-pull-policy`.
  - Role `SocialMediaEC2Role`.
- **2026-12-07:**
  - 06:32 — OIDC provider `token.actions.githubusercontent.com`, audience
    `sts.amazonaws.com`.
  - 06:54 — role `ask-my-pdf-staging-github-deploy`, maximum session 1 h. Its trust
    policy allows only `sts:AssumeRoleWithWebIdentity`, with `StringEquals` on
    `aud = sts.amazonaws.com` and `sub = repo:jishnusaha/ask-my-pdf:environment:staging`.
  - 07:15 — inline policy `staging-deploy-permissions`:
    - `EcrLogin`: `ecr:GetAuthorizationToken` on `*`;
    - `EcrPushPullAskMyPdf`, on the `ask-my-pdf` repository only: `DescribeImages`,
      `BatchCheckLayerAvailability`, `InitiateLayerUpload`, `UploadLayerPart`,
      `CompleteLayerUpload`, `PutImage`, `BatchGetImage`, `GetDownloadUrlForLayer`;
    - `UpdateStagingLambda`, on the `ask-my-pdf-staging` function only:
      `lambda:UpdateFunctionCode`, `lambda:GetFunctionConfiguration`.
    - Nothing else. In particular there is no `UpdateFunctionConfiguration`, so CD
      cannot change the Lambda's settings.
  - 07:20 — ECR lifecycle rule replaced. New rule: "Keep only the 10 newest images",
    `tagStatus: any`, `imageCountMoreThan 10`.
    - The old rule applied to untagged images only, so it never expired a tagged image.
    - The docs said it "keeps the 2 newest images". That was wrong.
    - Every image since 2026-11-09 was still in ECR: `e516b5c`, `fabad81`, `3592fa9`.

**GitHub (repository settings, by the user)**
- Environment `staging`:
  - deployment branches: custom policy, `main` only;
  - no required reviewers;
  - no `url` (it would publish the Function URL on the public Deployments page).
- Six **environment** secrets (names only): `AWS_ACCOUNT_ID`, `NEON_DIRECT_HOST`,
  `NEON_DB_NAME`, `NEON_DB_USER`, `NEON_DB_PASSWORD`, `STAGING_FUNCTION_URL`. There are no
  repository-level secrets. Two-factor authentication was already on.

**Docs (this entry's commit)**
- `CLAUDE.md`:
  - "CI" became "CI/CD", with the deploy job;
  - the Deployment intro, the Image bullet (lifecycle corrected), the migrations note,
    "Deploying by hand", the staging-on-Neon note and the footer.
- `README.md`:
  - the CI/CD section;
  - "Deploy by hand (rollback)", which replaces "Push and deploy" (lifecycle corrected,
    `CodeSha256` match now checked);
  - the migrations note, the project tree and the plans list;
  - the "Automatic rollback in CD" checklist line.
- `docs/plan/deployment/neon-database-plan.md`: status, D5 (as built), section 9 (where
  each secret lives), section 10 (rollback), progress.
- `docs/decisions/DECISIONS.md`: three entries.

## Why

Plan step D5. Every deploy was manual: build, push, `update-function-code` and Neon
migrations from the laptop. That was easy to get wrong:
- an image could be built from uncommitted files;
- a deploy could happen without migrating;
- someone could forget the `--query` that keeps the Lambda's secrets out of the
  terminal.

CD makes each deploy follow the same checked path, only after CI passes.

## How

- The concepts came first (CI vs CD, IAM, OIDC, GitHub environments, secrets vs
  variables, migrations during deploys), then the hands-on setup, one step at a time.
- **Rehearsal before the workflow existed:**
  - the image was rebuilt locally from `4adfe26`;
  - `migrate --plan` and `migrate` were run inside it against the local Docker database,
    through `host.docker.internal`, with `-e NAME` taking values from exported variables;
  - both exited 0 (`No planned migration operations.` / `No migrations to apply.`).
- **Choices** (decision log, 2026-12-08):
  - one workflow: `needs: checks`;
  - an OIDC role locked to the `staging` environment;
  - GitHub holds only what the deploy needs;
  - migrate inside the new image, after the push and before the switch;
  - 7-character SHA tags, with the build skipped when the tag already exists;
  - lifecycle rule: keep 10;
  - `paths-ignore` on `push` only;
  - one deploy at a time;
  - no automatic rollback yet.
- **`migrate --plan` was dropped** from the plan's D5. In an unattended job nobody reads
  it before `migrate` runs, and `migrate` itself prints each migration it applies.
- **Public logs.** The repo is public, and any logged-in GitHub user can read its logs.
  - GitHub masks secrets by exact match only. So the smoke test uses `curl -s` without
    `-S`: curl's error text would show the bare host, which is not an exact match of the
    secret URL.
  - `mask-aws-account-id` hides the account ID.
  - The `--query` stays on `update-function-code`.
- **Least privilege inside the job.** Database secrets and the Function URL are in the
  env of the one step that needs them, not the job env.
- **Action pin.**
  - `configure-aws-credentials` v6.3.2 was the newest tag on 2026-12-08
    (`git ls-remote --tags`; `v6.3.2` is a lightweight tag on `dc15517…`, and `v6^{}`
    resolves to the same commit).
  - Its inputs were read from its `action.yml`:
    - `audience` defaults to `sts.amazonaws.com`;
    - `role-session-name` defaults to `GitHubActions`;
    - the account ID is not masked by default;
    - the assume-role call is retried 12 times by default.

## Affected modules and behaviors

- **No application code or `Dockerfile` change.**
- **CD builds from a clean checkout.** The image contains committed files only. A laptop
  build's `COPY . .` also copies untracked files.
- **What a push to `main` now does,** unless every changed file matches `**.md` or
  `docs/**`:
  1. CI runs;
  2. if CI is green, the image is built (or reused) and pushed;
  3. staging Neon is migrated;
  4. the staging Lambda is switched;
  5. the smoke test runs.

  Docs-only pushes start no run. Pull requests run `checks` only; `deploy-staging` shows
  as skipped.
- **Neon staging gets `migrate` on every deploy.** It does nothing when no migration is
  pending. The old code keeps serving while it runs, so the expand/contract policy (plan
  section 8) is now required in practice, not just advised.
- **Records.**
  - Each CD deploy creates a GitHub deployment record for `staging`. A manual console or
    CLI deploy does not.
  - CloudTrail shows CD's `UpdateFunctionCode` calls under the session name
    `ask-my-pdf-staging-deploy`.
- **The smoke test** is one `GET /chats/api/`. It only reads the database and calls no
  paid API.

## Intended outcome

A push to `main` that passes CI is live on staging within about 2 minutes, with no
manual step. A failing check, build, migration or update leaves the previous image
serving.

Signal: after each green run, the Lambda's image digest matches the ECR image tagged
with the pushed commit. A run that fails before "Switch the Lambda" leaves the digest
unchanged.

## Verification

- **First run**, read through GitHub's public API:
  - run `48085206231`, attempt 1: event `push`, `main`, head `bd9f979`, `success`,
    14:45:29–14:47:21 UTC;
  - `checks` 33 s;
  - `deploy-staging` 69 s on `ubuntu-24.04-arm`: build+push 27 s, migrate 5 s,
    switch 13 s, smoke test 18 s (the first request to the new image was a cold start).
- **The Lambda afterwards** (AWS CLI, read-only, every call with `--query`):
  - `State` `Active`, `LastUpdateStatus` `Successful`, `LastModified` 14:46:48 UTC;
  - `ResolvedImageUri` digest `sha256:8eca019f…`, which is the ECR image tagged
    `bd9f979`, pushed 14:46:41 UTC;
  - `CodeSha256` is that digest without the `sha256:` prefix. This settles the README's
    "not checked yet".
- **Drill 1, re-run** (attempt 2, 14:54:44–14:56:36 UTC, `success`):
  - "Build and push the image" `skipped`;
  - migrate 14 s (this time it includes pulling the image from ECR);
  - switch 12 s;
  - smoke test 33 s.
- **Drill 2, manual rollback**, done by the user in the console. CloudTrail
  `UpdateFunctionCode` events:

  | Time (UTC) | Caller | Image |
  |---|---|---|
  | 14:46:49 | assumed role, session `ask-my-pdf-staging-deploy` | `ask-my-pdf:bd9f979` |
  | 14:55:49 | assumed role, session `ask-my-pdf-staging-deploy` | `ask-my-pdf:bd9f979` |
  | 15:09:13 | IAM user (console) | digest `8d9db575…` = `3592fa9` |
  | 15:13:01 | IAM user (console) | digest `8eca019f…` = `bd9f979` |

  - The user reported the URL working on both images.
  - Afterwards the Lambda was on `8eca019f…` (`bd9f979`), `LastModified` 15:13:01 UTC.
- **GitHub settings and records** (public API):
  - two `staging` deployments for `bd9f979`, 14:46:05 and 14:55:24 UTC;
  - environment `staging` has a `branch_policy` protection rule with custom branch
    policies.
- **AWS read back**, read-only: the role's trust conditions and maximum session, the
  inline policy (the only policy on the role), the OIDC provider, the lifecycle rule
  text, and repository tag mutability `IMMUTABLE`.
- **Before the commit:**
  - the workflow parsed with PyYAML (two jobs; nine deploy steps in order; the `if:` and
    the step-level `env` where intended);
  - `git diff` showed only the intended changes.
- **Success proves two things:**
  - the migrate step exited 0;
  - the smoke test got `200`. Its last line, `[ "$status" = "200" ]`, decides the step's
    result.

**Not verified:**
- **The step log text.** Downloading logs needs a GitHub login, so the exact `migrate`
  output was not read.
- **Failure paths, never exercised:**
  - a failing migrate stopping the job before the switch;
  - a failing smoke test;
  - a second deploy queueing behind a running one;
  - AWS refusing a token whose `sub` is not the `staging` environment;
  - the environment refusing a branch other than `main`;
  - a pull request run skipping the deploy (no PR opened since).
- **The `paths-ignore` skip.** The commit with these docs changes only `.md` files, so it
  should start no run. Check the Actions tab after pushing it.
- **A deploy that applies a migration.** None has been pending since `0004`.
- **The assume-role retry.** How long a misconfigured role takes to fail with the
  action's default 12 retries.

## Critical notes

- **No long-lived AWS keys** exist for GitHub any more. The old `GithubUser` key was
  deleted.
- **The deploy role can read the Lambda's environment variables.**
  - `wait function-updated` needs `lambda:GetFunctionConfiguration`, and that call's
    response includes `Environment.Variables`: `SECRET_KEY`, the database password and
    the API keys.
  - So any step in a `staging` deploy run could read them. Only `main` can use the
    environment, and only people with write access can change `main`.
  - Revisit before production: either accept it, or keep secrets out of the Lambda's
    environment variables.
- **Every migration must work with the code deployed before it** (plan section 8).
  Migrate runs before the switch, so the new schema and the old code overlap. If the
  switch fails, that overlap stays.
- **Rollback is manual.**
  - In the console: **Image → Deploy new image**, pick the previous tag. Or use
    `update-function-code` with `--query`.
  - Find the previous image in the repository's Deployments list for `staging`, or in
    ECR.
  - A manual rollback is not recorded on GitHub, and the next push to `main` deploys
    over it.
- **Don't push an image by hand for a commit CD will deploy.** CD would find the tag,
  skip its own build, and deploy the laptop image, which can include untracked files.
- **To undo this change:** remove the `deploy-staging` job (or the whole `if:` gate),
  then delete the role and the OIDC provider if CD is abandoned.
- **Follow-ups:**
  - branch protection requiring `checks` (the user deferred it);
  - automatic rollback (README plans list);
  - production: its own Neon project, Lambda, role and a `production` environment with a
    required reviewer;
  - build caching if builds get slow;
  - check that GitHub notifications are set to "Only notify for failed workflows";
  - Dependabot for the pinned actions.
