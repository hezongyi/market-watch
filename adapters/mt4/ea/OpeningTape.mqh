// The chart receives OnTick for its own symbol only. Never claim that polling
// another chart's MarketInfo recovered all intervening observations.
input bool EnableOpeningObservations = false;
input bool VerifiedOpeningDeviation = false;
#define MW_TAPE_SIZE 128
long mwTapeSince=0, mwTapeSeq=0, mwTapeStamp[MW_TAPE_SIZE];
double mwTapeBid[MW_TAPE_SIZE], mwTapeAsk[MW_TAPE_SIZE];
string mwTapeEpoch="";
uint mwTapeHeartbeat=0;

bool OpeningBounded() {
   long execution=-1;
   return VerifiedOpeningDeviation && SymbolInfoInteger(Symbol(),SYMBOL_TRADE_EXEMODE,execution)
      && execution==SYMBOL_TRADE_EXECUTION_INSTANT;
}
void OpeningObserve(bool tick) {
   if(!EnableOpeningObservations) return;
   long now=(long)TimeGMT()*1000;
   uint pulse=GetTickCount();
   if(!IsConnected() || !Bound()) { mwTapeSince=0; return; }
   if(mwTapeSince==0 || pulse-mwTapeHeartbeat>5000 || now<mwTapeSince ||
      (mwTapeSeq>0 && now<mwTapeStamp[(int)((mwTapeSeq-1)%MW_TAPE_SIZE)])) {
      mwTapeSince=now; mwTapeSeq=0;
      mwTapeEpoch=IntegerToString(now)+"-"+IntegerToString(pulse);
   }
   mwTapeHeartbeat=pulse;
   if(!tick) return;
   int slot=(int)(mwTapeSeq%MW_TAPE_SIZE);
   mwTapeStamp[slot]=now;
   mwTapeBid[slot]=MarketInfo(Symbol(),MODE_BID);
   mwTapeAsk[slot]=MarketInfo(Symbol(),MODE_ASK);
   mwTapeSeq++;
}
string OpeningJson() {
   if(!EnableOpeningObservations || mwTapeSince==0) return "";
   string s=Symbol();
   if(s!="EURUSD" && s!="USDCAD" && s!="XAUUSD" && s!="BTCUSD") return "";
   string rows="";
   for(long n=(mwTapeSeq>MW_TAPE_SIZE?mwTapeSeq-MW_TAPE_SIZE:0);n<mwTapeSeq;n++) {
      int i=(int)(n%MW_TAPE_SIZE);
      if(rows!="") rows+=",";
      rows+="["+IntegerToString(mwTapeStamp[i])+","+N(mwTapeBid[i])+","+N(mwTapeAsk[i])+"]";
   }
   return ",\"opening_tapes\":{"+Q(s)+":{\"since\":"+IntegerToString(mwTapeSince)+
      ",\"epoch\":"+Q(mwTapeEpoch)+",\"sequence\":"+IntegerToString(mwTapeSeq)+
      ",\"bounded_market\":"+B(OpeningBounded())+",\"ticks\":["+rows+"]}}";
}

// Additional fields are mandatory for v2. A v1 terminal rejects the length.
// No second use of the original slippage allowance after moving to market.
bool OpeningGuard(string &p[],int type,double bid,double ask,double &deviation) {
   if(!EnableOpeningObservations || mwTapeSince==0 || Symbol()!=p[10] ||
      p[28]!=mwTapeEpoch || p[9]!="open") return false;
   long cursor=StringToInteger(p[29]);
   if(cursor<1 || cursor>mwTapeSeq || mwTapeSeq-cursor>=MW_TAPE_SIZE) return false;
   bool buy=type==OP_BUY || type==OP_BUYSTOP || type==OP_BUYLIMIT;
   double d=buy?1:-1, level=StringToDouble(p[31]), limit=StringToDouble(p[32]);
   double bound=StringToDouble(p[33]), requested=StringToDouble(p[13]);
   double sl=StringToDouble(p[14]), tp=StringToDouble(p[15]);
   if(level<=0 || sl<=0 || limit<=0) return false;
   for(long n=cursor-1;n<=mwTapeSeq;n++) {
      int i=(int)(n%MW_TAPE_SIZE);
      double b=n==mwTapeSeq?bid:mwTapeBid[i], a=n==mwTapeSeq?ask:mwTapeAsk[i];
      double q=buy?a:b, closeSide=buy?b:a;
      if(b<=0 || a<b || a-b>StringToDouble(p[21]) || d*(closeSide-sl)<=0 ||
         (tp>0 && d*(closeSide-tp)>=0)) return false;
      if(p[30]=="original") {
         bool stop=type==OP_BUYSTOP || type==OP_SELLSTOP;
         if(type<2 || (stop?1:-1)*d*(q-level)>=0) return false;
      } else if(p[30]=="retest") {
         if((type!=OP_BUYLIMIT && type!=OP_SELLLIMIT) || bound<=0 ||
            d*(q-requested)<=0 || d*(q-bound)>0) return false;
      } else if(p[30]=="market") {
         if(type>=2 || !OpeningBounded() || q<MathMin(level,limit) || q>MathMax(level,limit)) return false;
      } else return false;
   }
   if(type<2) {
      double adverse=buy?MathMax(level,limit):MathMin(level,limit);
      double moved=MathAbs((buy?ask:bid)-requested);
      deviation=MathMin(deviation,MathMin(deviation-moved,d*(adverse-(buy?ask:bid))));
      if(deviation<=0) return false;
   }
   return true;
}
