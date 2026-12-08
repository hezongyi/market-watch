// A timer heartbeat never makes an unchanged broker quote fresh. After startup
// wait for a newly observed symbol tick; TimeCurrent can freeze across a weekend.
int quoteCount=4;
string quoteSymbols[1024]={"EURUSD","XAUUSD","USDCAD","USDCHF"};
datetime quoteNative[1024];
double quoteBid[1024],quoteAsk[1024];
bool quoteSeen[1024];
long quoteUtc[1024];
uint quoteMonotonic[1024];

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
   for(int i=0;i<quoteCount;i++) if(quoteSymbols[i]==symbol) return i;
   return -1;
}
void TrackExposure(string symbol) {
   if(QuoteIndex(symbol)>=0 || quoteCount>=ArraySize(quoteSymbols)) return;
   if(SymbolSelect(symbol,true)) quoteSymbols[quoteCount++]=symbol;
}
void ObserveBrokerQuotes(string receivedSymbol="") {
   for(int i=0;i<quoteCount;i++) {
      string s=quoteSymbols[i]; SymbolSelect(s,true);
      ObserveQuote(i,(datetime)MarketInfo(s,MODE_TIME),MarketInfo(s,MODE_BID),MarketInfo(s,MODE_ASK),
         (long)TimeGMT()*1000,GetTickCount(),s==receivedSymbol);
   }
}
bool QuoteFreshAt(int index,long utc,uint monotonic) {
   return index>=0 && index<quoteCount && quoteSeen[index] && quoteUtc[index]>0 && utc>=quoteUtc[index] && utc-quoteUtc[index]<=15000 &&
      (uint)(monotonic-quoteMonotonic[index])<=15000;
}
bool QuoteFresh(string symbol) {
   return QuoteFreshAt(QuoteIndex(symbol),(long)TimeGMT()*1000,GetTickCount());
}
long QuoteObservedAt(string symbol) {
   int i=QuoteIndex(symbol);
   return i>=0 ? quoteUtc[i] : 0;
}
