import React from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import MobileApp from "./MobileApp";
import "./controls.css";
import "./mobile.css";
import "./watch-a07.css";
import "./watch-controls.css";
import "./more-controls.css";
import "./tools.css";
import "./records-controls.css";
import "./data-controls.css";
import "./login-controls.css";
import "./chart-controls.css";
import "./logs.css";
import "./alerts-controls.css";
import "./trading/trading.css";

const router = createBrowserRouter([{ path: "*", element: <MobileApp /> }], { basename: "/m" });

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <RouterProvider router={router} />
  </React.StrictMode>,
);
