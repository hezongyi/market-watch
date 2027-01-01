import {api} from "../../api";
import {trading} from "./trading";
import { readBars } from "./barsReader";
import { createContext, useContext } from "react";

export const liveEnvironment = {
  api,
  trading,
  readBars,
  now: () => Date.now(),
  virtual: false,
  revision: 0,
  startLabel: "批准并启动值守",
};
export const TradingEnvironment = createContext(liveEnvironment);
export const useTradingEnvironment = () => useContext(TradingEnvironment);
