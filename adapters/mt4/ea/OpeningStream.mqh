// Terminal-local ring. The observer EA has no command reader or order functions.
#define MW_TAPE_SIZE 128
struct OpeningStream {
   long since, sequence, lastUtc, lastNative, stamp[MW_TAPE_SIZE];
   double bid[MW_TAPE_SIZE], ask[MW_TAPE_SIZE];
   bool tradable[MW_TAPE_SIZE];
   string epoch;
   uint heartbeat;
};
OpeningStream chartStream;
bool OpeningSymbol(string s) {
   return s=="EURUSD" || s=="USDCAD" || s=="XAUUSD" || s=="BTCUSD";
}
void SampleOpening(OpeningStream &t,bool tick) {
   long now=(long)TimeGMT()*1000;
   uint pulse=GetTickCount();
   if(!IsConnected()) {t.since=0;return;}
   long native=(long)MarketInfo(Symbol(),MODE_TIME);
   if(tick) {
      // Dukascopy wall time is New York + 7 hours. OnTick's server time
      // must agree with the tick, even when the local clock jumped.
      long gap=native-now/1000;
      if(native<=0 || MathAbs(native-(long)TimeCurrent())>2 ||
         (MathAbs(gap-7200)>5 && MathAbs(gap-10800)>5) ||
         (t.since>0 && native<t.lastNative)) {t.since=0;return;}
   }
   if(t.since==0 || pulse-t.heartbeat>5000 || now<t.lastUtc ||
      MathAbs(now-t.lastUtc-(long)(pulse-t.heartbeat))>1500 ||
      (t.sequence>0 && now<t.stamp[(int)((t.sequence-1)%MW_TAPE_SIZE)])) {
      t.since=now; t.sequence=0; t.lastNative=0;
      t.epoch=IntegerToString(ChartID())+"-"+IntegerToString(now)+"-"+IntegerToString(pulse);
   }
   t.heartbeat=pulse; t.lastUtc=now;
   if(!tick) return;
   t.lastNative=native;
   int slot=(int)(t.sequence%MW_TAPE_SIZE);
   t.stamp[slot]=now;
   t.bid[slot]=MarketInfo(Symbol(),MODE_BID);
   t.ask[slot]=MarketInfo(Symbol(),MODE_ASK);
   t.tradable[slot]=MarketInfo(Symbol(),MODE_TRADEALLOWED)>0;
   t.sequence++;
}
string StreamPath(string s) {
   return "MWBridge\\observe-"+IntegerToString(AccountNumber())+"-"+s+".bin";
}
