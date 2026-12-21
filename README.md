# Personal Portfolio Website

A minimalist, dark-themed personal portfolio website reflecting an indie/alternative aesthetic. Built with a focus on clean code and user experience, this site serves as the central hub for my academic journey in Computer Engineering & AI, technical projects, and technical writing.

## 🌐 Live Demo
You can visit the live version of the website here: **https://berkyagizk.github.io/**

## ✨ Key Features
* **Bilingual Architecture (EN/TR):** Fully integrated language toggle to cater to both local and global connections.
* **Minimalist Dark UI:** Designed with a clean, dark-themed aesthetic that prioritizes readability and smooth navigation.
* **Integrated Sections:**
    * **About & Education:** Details about my background, including my specialization in Artificial Intelligence.
    * **Experience:** Timeline of my professional growth, internships, and research goals.
    * **Projects Showcase:** Direct links and summaries of my software engineering and machine learning repositories.
    * **Writings:** A dedicated section highlighting my published articles on Medium and LinkedIn.
* **Downloadable CV:** A one-click resume download for recruiters and academic researchers.
* **Email Contact:** Native email links and a selectable email address.

## 🛠️ Technologies & Tools
* **Markup & Styling:** HTML5, CSS3, **Tailwind CSS** (for rapid, utility-first styling and responsive design).
* **Publishing:** GitHub Pages publishes from the root of the main branch. The latest Pages deployment attempt failed. Deployment and live verification of the Phase 1 candidate remain pending.

## 🚀 Local Development
This is a static HTML, CSS, and vanilla JavaScript site. The CSS build uses Node.js **26.15.1 LTS**, native pnpm **12.29.0**, and Tailwind CSS **3.4.17**.

On Windows x64, provision the portable archives from the official releases. Verify the Node.js archive against its signed `SHASUMS256.txt` using the Node.js release keys. For pnpm, verify the signed release tag and the build attestation for `pnpm-win32-x64.zip`. The attestation must bind the archive's SHA-256 to the tagged `pnpm/pnpm` release workflow. Extract the verified archives and put their executable directories first on PATH for the current PowerShell session. [Node.js 26.15.1 downloads](https://nodejs.org/download/release/v26.15.1/) · [pnpm 12.29.0 release](https://github.com/pnpm/pnpm/releases/tag/v12.29.0)

When migrating from npm, use a clean checkout without a `node_modules` directory. If you need to keep an existing npm installation, move its `node_modules` directory aside before installing with pnpm.

Run these commands from the repository root in that session. The environment settings keep the toolchain pinned, disable automatic installs and lifecycle hooks, and require TLS and store integrity verification.

```powershell
$nodeExe = (Get-Command node.exe -CommandType Application -ErrorAction Stop).Source
$pnpmExe = (Get-Command pnpm.exe -CommandType Application -ErrorAction Stop).Source

$env:PNPM_CONFIG_PM_ON_FAIL = 'ignore'
$env:PNPM_CONFIG_RUNTIME = 'false'
$env:PNPM_CONFIG_RUNTIME_ON_FAIL = 'error'
$env:PNPM_CONFIG_VERIFY_DEPS_BEFORE_RUN = 'error'
$env:PNPM_CONFIG_IGNORE_SCRIPTS = 'true'
$env:PNPM_CONFIG_IGNORE_PNPMFILE = 'true'
$env:PNPM_CONFIG_ENABLE_PRE_POST_SCRIPTS = 'false'
$env:PNPM_CONFIG_REGISTRY = 'https://registry.npmjs.org/'
$env:PNPM_CONFIG_STRICT_SSL = 'true'
$env:PNPM_CONFIG_VERIFY_STORE_INTEGRITY = 'true'
$env:PNPM_CONFIG_STRICT_STORE_PKG_CONTENT_CHECK = 'true'

$nodeVersion = & $nodeExe --version
if ($LASTEXITCODE -ne 0 -or $nodeVersion -ne 'v26.15.1') { throw 'Expected Node.js v26.15.1' }
$pnpmVersion = & $pnpmExe --version
if ($LASTEXITCODE -ne 0 -or $pnpmVersion -ne '12.29.0') { throw 'Expected native pnpm 12.29.0' }

& $pnpmExe install --frozen-lockfile --ignore-scripts
if ($LASTEXITCODE -ne 0) { throw 'Frozen pnpm installation failed' }
& $pnpmExe run build:css
if ($LASTEXITCODE -ne 0) { throw 'CSS build failed' }
```

`pmOnFail=ignore` keeps pnpm from downloading or recording a package-manager bootstrap for the imported lockfile. The explicit version check above enforces the pnpm pin.

`assets/css/site.css` contains manually maintained styles. `assets/css/tailwind.css` is the generated utility stylesheet. Rebuild it after changing Tailwind classes or build inputs, then review and commit it alongside the relevant source changes. For watch mode, run `& $pnpmExe run build:css --watch` in the configured session.

The freshness check passes only when the build succeeds and the generated stylesheet matches the version in HEAD.

```powershell
& $pnpmExe run build:css
if ($LASTEXITCODE -ne 0) { throw 'CSS build failed' }

git diff --exit-code HEAD -- assets/css/tailwind.css
if ($LASTEXITCODE -ne 0) { throw 'Generated CSS differs from HEAD or Git verification failed' }
```

For a local preview, serve the repository root with a static HTTP server, such as `python -m http.server 8000`, and open `http://localhost:8000/`. The pages and generated stylesheet are static files. Production serving requires no Node.js server or build step. The existing GitHub Pages publishing configuration remains unchanged.

## Regression tests

Both suites require Python 3.12 and run without Node.js, npm, pnpm, or installed project dependencies. Only the browser suite requires Google Chrome. Set `PORTFOLIO_CHROME_BIN` to the Chrome executable path to override automatic discovery.

Run both commands from the repository root.

```text
python -B -m unittest discover -s tests -p "test_*.py" -v
python -B tests/browser/test_browser_site.py -v
```

Local Windows verification passed all nine static tests and six browser test groups. The December 14, 2026 Quality run tested commit `4e81cdd1ef34db09aa41ff1fa1084d5501581016` on Ubuntu 24.04. Both jobs passed, with nine static tests and six browser test groups. [Quality workflow run](https://github.com/berkyagizk/berkyagizk.github.io/actions/runs/49272044730)

The isolated Windows frozen install used fresh stores and independently verified package archives. Its Tailwind build reproduced the committed CSS byte-for-byte. The development commands above do not independently verify user configuration or existing caches.

The December 16, 2026 Quality run tested commit `0f9b7b250cef400359113238570fde52099887cb` on Ubuntu 24.04 x64. Nine static tests and six browser test groups passed. The Linux job verified the pinned Node.js 26.15.0 and native pnpm 12.29.0 artifacts, checked package integrity during a frozen, script-disabled install, and ran the toolchain unprivileged in a loopback-only network namespace. The Windows and Linux builds both reproduced the historical **16,166-byte** stylesheet with SHA-256 `03a039d9c8ee35cf50d18ad0abcd07443b0e0db8ce9e7ba1ca292f1d28988d1e`. The pinned Browserslist data can produce an outdated `caniuse-lite` warning. [Quality workflow run](https://github.com/berkyagizk/berkyagizk.github.io/actions/runs/49844149508)

Node.js 26.15.1 fixes CVE-2026-143945. On December 18, 2026, an isolated Windows frozen install and build used the patched runtime with native pnpm 12.29.0, Tailwind CSS 3.4.17, and the unchanged dependency graph. The generated stylesheet matched the committed copy byte-for-byte. The Windows result covers fresh stores and verified package inputs. The SQLite FTS5 advisories remain relevant to workloads that use FTS5, and the pnpm findings and incomplete binary SBOM below still apply. [Node.js security advisory](https://nodejs.org/en/blog/vulnerability/december-2026-json-parse-vulnerability)

On December 18, 2026, the permanent gate passed on a push to ci/css-freshness-gate at commit f432ef06d0c2a2ef8ea92e867afbf6c195ba9009. Attempt 1 passed six browser test groups. The failed-job rerun passed nine static tests and reproduced the same stylesheet byte-for-byte on Ubuntu 24.04 x64 with Node.js 26.15.1, native pnpm 12.29.0, and Tailwind CSS 3.4.17. [Quality run 50377723909, successful attempt 2](https://github.com/berkyagizk/berkyagizk.github.io/actions/runs/50377723909/attempts/2)

The permanent Quality CSS gate rebuilds from the exact event commit and compares the fresh output byte-for-byte with that commit's stylesheet. For pull requests targeting `main`, it checks the GitHub-provided synthetic merge commit. Regenerate and commit the stylesheet whenever source changes alter the output. The December 16 run verified the migration-specific job. Pull-request, manual-dispatch, and main-push execution of the current Quality workflow remain unverified.

The gate uses GitHub-hosted runners with a read-only workflow token and no deployment steps. The loopback-only namespace isolates toolchain network access. Filesystem and process access remain subject to the runner and its unprivileged user.

The native pnpm distribution still has two low-severity `tar@8.1.5` findings and a possible medium-severity Rust `rsa` finding. The binary software bill of materials is incomplete, and the applicability of the Rust advisory to the executable remains unverified. [tar checksum advisory](https://github.com/isaacs/node-tar/security/advisories/GHSA-2h56-6pjq-xv8m) · [tar Linux and macOS advisory](https://github.com/isaacs/node-tar/security/advisories/GHSA-4fq2-59rh-c7cw) · [Rust rsa advisory](https://github.com/advisories/GHSA-c38w-74pg-36hr)
