// The chart receives OnTick for its own symbol only. Never claim that polling
// another chart's MarketInfo recovered all intervening observations.
input bool EnableOpeningObservations = false;
input bool VerifiedOpeningDeviation = false;
#include "OpeningStream.mqh"
bool OpeningBounded(string s) {
   long execution=-1;
   return VerifiedOpeningDeviation && SymbolInfoInteger(s,SYMBOL_TRADE_EXEMODE,execution)
      && execution==SYMBOL_TRADE_EXECUTION_INSTANT;
}
void OpeningObserve(bool tick) {
   if(!EnableOpeningObservations || !Bound()) {chartStream.since=0;return;}
   SampleOpening(chartStream,tick);
}
bool ReadStream(string s,OpeningStream &t) {
   int f=FileOpen(StreamPath(s),FILE_READ|FILE_BIN|FILE_ANSI|FILE_SHARE_READ);
   if(f==INVALID_HANDLE) return false;
   int size=FileReadInteger(f);
   if(size<=0 || size>200) {FileClose(f);return false;}
   string header=FileReadString(f,size),prefix=AccountServer()+"|"+s+"|";
   t.epoch=StringSubstr(header,StringLen(prefix));
   long published=FileReadLong(f);
   t.since=FileReadLong(f);
   t.sequence=FileReadLong(f);
   if(StringFind(header,prefix)!=0 || StringLen(t.epoch)==0 || t.sequence<0 || t.since<=0 ||
      published>(long)TimeGMT() || (long)TimeGMT()-published>2 ||
      FileSize(f)!=4+size+32+28*MathMin(MW_TAPE_SIZE,t.sequence)) {FileClose(f);return false;}
   for(long n=(t.sequence>MW_TAPE_SIZE?t.sequence-MW_TAPE_SIZE:0);n<t.sequence;n++) {
      int k=(int)(n%MW_TAPE_SIZE);
      t.stamp[k]=FileReadLong(f);
      t.bid[k]=FileReadDouble(f);
      t.ask[k]=FileReadDouble(f);
      t.tradable[k]=FileReadInteger(f)==1;
   }
   bool ok=FileReadLong(f)==t.sequence;
   FileClose(f);
   return ok;
}
string StreamJson(string s,OpeningStream &t) {
   string rows="",flags="";
   for(long n=(t.sequence>MW_TAPE_SIZE?t.sequence-MW_TAPE_SIZE:0);n<t.sequence;n++) {
      int i=(int)(n%MW_TAPE_SIZE);
      if(rows!="") {rows+=",";flags+=",";}
      rows+="["+IntegerToString(t.stamp[i])+","+N(t.bid[i])+","+N(t.ask[i])+"]";
      flags+=B(t.tradable[i]);
   }
   return Q(s)+":{\"since\":"+IntegerToString(t.since)+",\"epoch\":"+Q(t.epoch)+
     ",\"sequence\":"+IntegerToString(t.sequence)+",\"bounded_market\":"+B(OpeningBounded(s))+
     ",\"tradable\":["+flags+"],\"ticks\":["+rows+"]}";
}
string OpeningJson() {
   if(!EnableOpeningObservations || !Bound() || !IsConnected()) return "";
   string names[4]={"EURUSD","USDCAD","XAUUSD","BTCUSD"},rows="";
   OpeningStream other;
   for(int i=0;i<4;i++) {
      string s=names[i],item="";
      if(s==Symbol()) { if(chartStream.since>0) item=StreamJson(s,chartStream); }
      else if(ReadStream(s,other)) item=StreamJson(s,other);
      if(item!="") rows+=(rows==""?"":",")+item;
   }
   return rows==""?"":",\"opening_tapes\":{"+rows+"}";
}

// Additional fields are mandatory for v2. A v1 terminal rejects the length.
// No second use of the original slippage allowance after moving to market.
bool GuardStream(OpeningStream &t,string &p[],int type,double bid,double ask,double &deviation) {
   if(t.since==0 || MarketInfo(p[10],MODE_TRADEALLOWED)<=0 ||
      p[28]!=t.epoch || p[9]!="open") return false;
   long cursor=StringToInteger(p[29]);
   if(cursor<1 || cursor>t.sequence || t.sequence-cursor>=MW_TAPE_SIZE) return false;
   bool buy=type==OP_BUY || type==OP_BUYSTOP || type==OP_BUYLIMIT;
   double d=buy?1:-1, level=StringToDouble(p[31]), limit=StringToDouble(p[32]);
   double bound=StringToDouble(p[33]), requested=StringToDouble(p[13]);
   double sl=StringToDouble(p[14]), tp=StringToDouble(p[15]);
   if(level<=0 || sl<=0 || limit<=0) return false;
   long previous=t.stamp[(int)((cursor-1)%MW_TAPE_SIZE)];
   for(long n=cursor-1;n<=t.sequence;n++) {
      int i=(int)(n%MW_TAPE_SIZE);
      long observed=n==t.sequence?(long)TimeGMT()*1000:t.stamp[i];
      if(type<2 && (observed<previous || observed-previous>15000)) return false;
      previous=observed;
      double b=n==t.sequence?bid:t.bid[i], a=n==t.sequence?ask:t.ask[i];
      double q=buy?a:b, closeSide=buy?b:a;
      if((n<t.sequence && !t.tradable[i]) || b<=0 || a<b || a-b>StringToDouble(p[21]) || d*(closeSide-sl)<=0 ||
         (tp>0 && d*(closeSide-tp)>=0)) return false;
      if(p[30]=="original") {
         bool stop=type==OP_BUYSTOP || type==OP_SELLSTOP;
         if(type<2 || (stop?1:-1)*d*(q-level)>=0) return false;
      } else if(p[30]=="retest") {
         if((type!=OP_BUYLIMIT && type!=OP_SELLLIMIT) || bound<=0 ||
            d*(q-requested)<=0 || d*(q-bound)>0) return false;
      } else if(p[30]=="market") {
         if(type>=2 || !OpeningBounded(p[10]) || q<MathMin(level,limit) || q>MathMax(level,limit)) return false;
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

bool OpeningGuard(string &p[],int type,double bid,double ask,double &deviation) {
   if(!EnableOpeningObservations || !Bound() || !OpeningSymbol(p[10])) return false;
   if(p[10]==Symbol()) return GuardStream(chartStream,p,type,bid,ask,deviation);
   OpeningStream other;
   if(!ReadStream(p[10],other) || other.sequence<1) return false;
   int i=(int)((other.sequence-1)%MW_TAPE_SIZE);
   return other.bid[i]==bid && other.ask[i]==ask && GuardStream(other,p,type,bid,ask,deviation);
}
