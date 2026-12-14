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
* **Publishing:** Configured for **GitHub Pages**. The last known deployment failed, and successful deployment is pending verification.

## 🚀 Local Development
This is a static HTML, CSS, and vanilla JavaScript site. Use Node.js **26.15.0 LTS** and npm **11.21.3** for development. The build uses Tailwind CSS **3.4.17**.

```text
node --version
npm --version
npm ci --ignore-scripts
npm run build:css
```

`assets/css/site.css` contains manually maintained styles. `assets/css/tailwind.css` is the generated utility stylesheet. After changing Tailwind utility classes in the HTML, regenerate the CSS and review and commit the stylesheet with the source changes. During development, `npm run build:css -- --watch` is optional.

Once the generated stylesheet is committed, rebuild and check its freshness:

```text
npm run build:css
git diff --exit-code -- assets/css/tailwind.css
```

For a local preview, serve the repository root with a static HTTP server, such as `python -m http.server 8000`, and open `http://localhost:8000/`. The pages and generated stylesheet are static files. Production serving requires no Node.js server or build step. The existing GitHub Pages publishing configuration remains unchanged.

## Regression tests

Both suites require Python 3.12 and run without Node.js, npm, pnpm, or installed project dependencies. Only the browser suite requires Google Chrome. Set `PORTFOLIO_CHROME_BIN` to the Chrome executable path to override automatic discovery.

Run both commands from the repository root.

```text
python -B -m unittest discover -s tests -p "test_*.py" -v
python -B tests/browser/test_browser_site.py -v
```

The Quality workflow is configured to run these suites as independent Ubuntu 24.04 jobs. Remote CI verification is pending.

The npm commands above document the pinned build configuration. Execution of the package-manager toolchain remains blocked. Dependency installation, CSS build freshness, toolchain security, and Windows/Linux CSS build reproducibility checks remain deferred.
