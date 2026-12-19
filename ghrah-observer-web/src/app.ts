import { createApp } from "vue";
import { Desktop } from "./desktop/shell.ts";
import { Page } from "./page/page.ts";

createApp(location.pathname === "/desktop" ? Desktop : Page).mount("#app");
