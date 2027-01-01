import PracticePage from "./simulation/PracticePage";
import SimulationPage from "./simulation/SimulationPage";
import { TradingSession } from "./trading/trading";
import React from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import MobileApp from "./MobileApp";
import "./controls.css";
import "./mobile.css";
import "./watch-a07.css";
import "./watch-controls.css";
import "./more-controls.css";
import "./watch-home.css";
import "./tools.css";
import "./records-controls.css";
import "./data-controls.css";
import "./login-controls.css";
import "./chart-controls.css";
import "./logs.css";
import "./alerts-controls.css";
import "./trading/trading.css";

const startup = location.pathname === "/m/trading"
  ? TradingSession.lastSession(location.origin).catch(()=>undefined) : undefined;
const simulation = /^\/m\/simulation(?:\/([a-f0-9-]{36}))?(?:\/.*)?$/.exec(location.pathname);
const practice = /^\/m\/practice(?:\/([a-f0-9-]{36}))?(?:\/.*)?$/.exec(location.pathname);
const router = practice ? createBrowserRouter([{path:"*",element:<PracticePage id={practice[1]}/>}],{basename:"/m/practice"+(practice[1]?"/"+practice[1]:"")}) : simulation ? createBrowserRouter([{path:"*",element:<SimulationPage id={simulation[1]}/>}],{basename:"/m/simulation"+(simulation[1]?"/"+simulation[1]:"")}) : createBrowserRouter([{ path: "*", element: <MobileApp startup={startup} /> }], { basename: "/m" });

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <RouterProvider router={router} />
  </React.StrictMode>,
);
