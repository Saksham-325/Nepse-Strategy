const menuButton = document.querySelector(".nav-toggle");
const navigation = document.getElementById("nav-links");

if (menuButton && navigation) {
    const narrowScreen = window.matchMedia("(max-width: 900px)");
    function setMenu(open) {
        navigation.hidden = narrowScreen.matches && !open;
        menuButton.setAttribute("aria-expanded", String(open && narrowScreen.matches));
        menuButton.textContent = open && narrowScreen.matches ? "Close menu" : "Menu";
    }
    function syncMenu() {
        menuButton.hidden = !narrowScreen.matches;
        setMenu(false);
    }
    menuButton.addEventListener("click", () => {
        setMenu(menuButton.getAttribute("aria-expanded") !== "true");
    });
    navigation.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && narrowScreen.matches) {
            setMenu(false);
            menuButton.focus();
        }
    });
    narrowScreen.addEventListener("change", syncMenu);
    syncMenu();
    navigation.querySelectorAll("a").forEach((link) => {
        if (new URL(link.href).pathname === window.location.pathname) {
            link.setAttribute("aria-current", "page");
        }
    });
}
