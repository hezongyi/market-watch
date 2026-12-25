declare module "mw-chart:indicator-coordinator" {
  export function chartIndicatorReadBatch(
    read: (...args: any[]) => Promise<any>,
  ): (
    ticker: string,
    res: string,
    args: unknown,
    current: () => boolean,
    version: string,
  ) => Promise<any>;
  export function chartIndicatorRows(
    result: any,
    page: any,
    meta: any,
    params: any,
    inputs: any,
    chartTime: (bar: any) => number,
  ): {
    rows: {
      time: number;
      sourceTime: number;
      values: (number | null)[];
      drawing?: Record<string, number>;
    }[];
    offsets: Record<string, number>;
  };
}
declare module "mw-chart:indicator-picker" {
  export function indicatorMatches<T>(entries: T[], query: string): T[];
}
declare module "mw-chart:composite-display-batches" {
  export function chartDisplayBatches(options: {
    accept(owner: unknown, event: any): void;
    settle(key: string, current: () => boolean): Promise<void>;
    report(key: string, error: Error | null, reload: boolean): void;
  }): {
    enqueue(
      key: string,
      owner: unknown,
      event: any,
      current: () => boolean,
    ): void;
    dispose(): void;
  };
}
declare module "mw-chart:paio-display" {
  export function paioObjects(
    snapshot: unknown,
    inputs: unknown,
    chart: unknown,
  ): Map<string, any>;
}
declare module "mw-chart:nr-breakout-display" {
  export function nrBreakoutObjects(
    rows: unknown[],
    inputs: unknown,
  ): Map<string, any>;
}
declare module "mw-chart:price-format" {
  export function chartPricePrecision(
    info: unknown,
  ): null | ((price: number) => number);
}
