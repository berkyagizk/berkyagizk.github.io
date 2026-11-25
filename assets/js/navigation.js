const navigation = document.querySelector('[data-site-nav]');
const menuButton = navigation?.querySelector('[aria-controls="site-nav-links"]');
const menuLinks = navigation?.querySelector('#site-nav-links');

if (menuButton && menuLinks) {
    // Keep in sync with the navigation media query in the four pages.
    const desktop = window.matchMedia('(min-width: 1024px)');

    function setExpanded(expanded) {
        menuButton.setAttribute('aria-expanded', String(expanded));
        menuLinks.hidden = !expanded;
    }

    function updateLayout() {
        if (desktop.matches) {
            setExpanded(true);
            if (document.activeElement === menuButton) {
                menuLinks.querySelector('a').focus();
            }
            menuButton.hidden = true;
        } else {
            menuButton.hidden = false;
            setExpanded(menuLinks.contains(document.activeElement));
        }
    }

    menuButton.addEventListener('click', () => {
        if (desktop.matches) return;
        const opening = menuLinks.hidden;
        if (!opening && menuLinks.contains(document.activeElement)) {
            menuButton.focus();
        }
        setExpanded(opening);
    });

    navigation.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape' || desktop.matches || menuLinks.hidden) return;
        if (event.target !== menuButton && !menuLinks.contains(event.target)) return;

        event.preventDefault();
        menuButton.focus();
        setExpanded(false);
    });

    menuLinks.addEventListener('click', (event) => {
        const link = event.target.closest('a[href^="#"]');
        if (!link || desktop.matches || event.defaultPrevented || event.button !== 0
            || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;

        const heading = document.getElementById(link.hash.slice(1))?.querySelector('h2');
        if (!heading) return;

        setExpanded(false);
        // Let the link update the fragment and scroll before placing focus in the section.
        requestAnimationFrame(() => {
            if (window.location.hash !== link.hash) return;
            if (!heading.hasAttribute('tabindex')) {
                heading.setAttribute('tabindex', '-1');
                heading.addEventListener('blur', () => heading.removeAttribute('tabindex'), { once: true });
            }
            heading.focus({ preventScroll: true });
        });
    });

    desktop.addEventListener('change', updateLayout);
    updateLayout();
}
