import next from "eslint-config-next";

const config = [
    ...next,
    {
        // Surface React Compiler migration diagnostics alongside hook dependency warnings.
        rules: {
            "react-hooks/set-state-in-effect": "warn",
            "react-hooks/purity": "warn",
        },
    },
];
export default config;
