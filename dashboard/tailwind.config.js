/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: "#08090A",
        sidebar: "#0C0D0E",
        panel: "#101113",
        elevated: "#15171A",
        hover: "#181A1E",
        line: "#1F2227",
        "line-strong": "#2C3037",
        fg: "#F4F5F6",
        "fg-secondary": "#B4B8BF",
        "fg-muted": "#727883",
        "fg-dim": "#4E535B",
        status: {
          green: "#3DD68C",
          "green-bg": "rgba(61, 214, 140, 0.10)",
          amber: "#F0B429",
          "amber-bg": "rgba(240, 180, 41, 0.10)",
          red: "#F2555A",
          "red-bg": "rgba(242, 85, 90, 0.11)",
          blue: "#6BA1FF",
          "blue-bg": "rgba(107, 161, 255, 0.11)",
          violet: "#9B8CFF",
          "violet-bg": "rgba(155, 140, 255, 0.11)",
        },
      },
      fontFamily: {
        sans: ['"Inter"', "system-ui", "-apple-system", "sans-serif"],
        mono: ['"JetBrains Mono"', "ui-monospace", "SFMono-Regular", "monospace"],
      },
    },
  },
  plugins: [],
};
