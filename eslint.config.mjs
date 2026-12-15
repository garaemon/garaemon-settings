import js from "@eslint/js";
import stylistic from "@stylistic/eslint-plugin";
import html from "eslint-plugin-html";
import globals from "globals";

export default [
  {
    // The project-init templates scaffold generated projects. They import
    // packages this repository never installs and ship their own
    // eslint.config.js, so linting them here reports missing modules rather
    // than real defects.
    ignores: ["claude-skills/skills/project-init/templates/**"],
  },
  js.configs.recommended,
  {
    // eslint-plugin-html extracts each <script> body and hands it to the rules
    // below, so a template that inlines its own JavaScript gets the same checks
    // as a standalone .js file.
    files: ["**/*.html"],
    plugins: { html },
    languageOptions: {
      sourceType: "script",
      globals: globals.browser,
    },
    // The templates start each <script> body at column 0, not one level
    // deeper than the tag, so the indent rule measures from column 0.
    settings: { "html/indent": "0" },
  },
  {
    // Pages inline these files as classic scripts, which share their
    // top-level functions with the page's module script as globals.
    files: ["claude-skills/skills/branch-review/templates/shared/*.js"],
    languageOptions: {
      sourceType: "script",
      globals: globals.browser,
    },
  },
  {
    plugins: { "@stylistic": stylistic },
    rules: {
      "no-var": "error",
      "prefer-const": "error",
      // A block such as `if (done) { return; }` hides its body on the line of
      // its condition, so every block body goes on lines of its own.
      "@stylistic/brace-style": ["error", "1tbs", { allowSingleLine: false }],
      "@stylistic/indent": ["error", 2, { flatTernaryExpressions: true }],
      "@stylistic/no-trailing-spaces": "error",
    },
  },
];
