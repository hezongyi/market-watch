// A timer heartbeat never makes an unchanged broker quote fresh. After startup
// wait for a newly observed symbol tick; TimeCurrent can freeze across a weekend.
string quoteSymbols[4]={"EURUSD","XAUUSD","USDCAD","USDCHF"};
datetime quoteNative[4];
double quoteBid[4],quoteAsk[4];
bool quoteSeen[4];
long quoteUtc[4];
uint quoteMonotonic[4];

void ObserveQuote(int index,datetime native,double bid,double ask,long utc,uint monotonic,bool receivedTick=false) {
   if(native<=0 || bid<=0 || ask<bid) { quoteUtc[index]=0; quoteMonotonic[index]=0; }
   bool changed=quoteSeen[index] && native>=quoteNative[index] && (native!=quoteNative[index] || bid!=quoteBid[index] || ask!=quoteAsk[index]);
   if(native>0 && bid>0 && ask>=bid && (changed || receivedTick)) {
      quoteUtc[index]=utc; quoteMonotonic[index]=monotonic;
   }
   quoteNative[index]=native; quoteBid[index]=bid; quoteAsk[index]=ask;
   quoteSeen[index]=native>0 && bid>0 && ask>=bid;
}
int QuoteIndex(string symbol) {
   for(int i=0;i<4;i++) if(quoteSymbols[i]==symbol) return i;
   return -1;
}
void ObserveBrokerQuotes(string receivedSymbol="") {
   for(int i=0;i<4;i++) {
      string s=quoteSymbols[i]; SymbolSelect(s,true);
      ObserveQuote(i,(datetime)MarketInfo(s,MODE_TIME),MarketInfo(s,MODE_BID),MarketInfo(s,MODE_ASK),
         (long)TimeGMT()*1000,GetTickCount(),s==receivedSymbol);
   }
}
bool QuoteFreshAt(int index,long utc,uint monotonic) {
   return index>=0 && index<4 && quoteSeen[index] && quoteUtc[index]>0 && utc>=quoteUtc[index] && utc-quoteUtc[index]<=15000 &&
      (uint)(monotonic-quoteMonotonic[index])<=15000;
}
bool QuoteFresh(string symbol) {
   return QuoteFreshAt(QuoteIndex(symbol),(long)TimeGMT()*1000,GetTickCount());
}
long QuoteObservedAt(string symbol) {
   int i=QuoteIndex(symbol);
   return i>=0 ? quoteUtc[i] : 0;
}
