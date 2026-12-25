string MinuteHistory(string &symbols[]) {
   static long refreshed[4];
   static long backfill_attempted[4];
   static string cached[4];
   static bool backfill_ready[4];
   long now=(long)TimeGMT();
   long delta=(long)TimeCurrent()-now;
   long offset=(long)MathRound((double)delta/900)*900;
   if(MathAbs((double)(delta-offset))>15 || MathAbs((double)offset)>50400) return ",\"mt4_minutes\":{}";
   string result="";
   for(int k=0;k<ArraySize(symbols) && k<ArraySize(refreshed);k++) {
      string s=symbols[k];
      if(!QuoteFresh(s)) continue;
      bool full_backfill=!backfill_ready[k];
      bool minute_changed=now/60!=refreshed[k]/60;
      bool backfill_retry_due=full_backfill && (backfill_attempted[k]==0 || now-backfill_attempted[k]>=60);
      if(minute_changed && (!full_backfill || backfill_retry_due)) {
         MqlRates candles[];
         // CopyRates may return only the history already loaded in the terminal.
         // Retry the bounded startup backfill until the whole window is present;
         // only then switch to the short correction overlap.
         int depth=full_backfill?2880:12;
         // Read the forming bar in the same snapshot. Until the first tick
         // rolls it forward, shift 1 still points to the previous minute.
         int count=CopyRates(s,PERIOD_M1,0,depth+1,candles);
         bool synchronized=SeriesInfoInteger(s,PERIOD_M1,SERIES_SYNCHRONIZED)!=0;
         if(full_backfill) backfill_attempted[k]=now;
         if(count<2 || (long)candles[count-1].time-offset!=now/60*60) continue;
         count--;
         long last=(long)candles[count-1].time-offset;
         if(last+60>now || last<now-180) continue;
         string data="";
         for(int i=0;i<count;i++) {
            long start=(long)candles[i].time-offset;
            if(start+60>now || start<now-259200 || candles[i].low<=0) continue;
            data+=(data==""?"":",")+"["+IntegerToString(start*1000)+","+N(candles[i].open)+","+
                N(candles[i].high)+","+N(candles[i].low)+","+N(candles[i].close)+"]";
         }
         if(data=="") continue;
         if(full_backfill && count>=depth && synchronized) backfill_ready[k]=true;
         refreshed[k]=now;
         cached[k]=Q(s)+":["+data+"]";
      }
      if(now-refreshed[k]<5) result+=(result==""?"":",")+cached[k];
   }
   return ",\"mt4_minutes\":{"+result+"}";
}

// A separate mailbox is deliberately unable to submit, cancel or modify orders.
void RecoveryWait(string request,string reason,int count=-1) {
   static string last="";
   string key=request+":"+reason;
   if(key==last) return;
   last=key;
   Print("M1 recovery: ",reason,", bars=",count);
   Atomic("minutes.status",reason+"\t"+IntegerToString(count)+"\t"+IntegerToString((long)TimeGMT()));
}
void RecoverMinutes() {
   if(BoundEnvironment!="demo" || !Bound() || !IsConnected()) return;
   static string answered="";
   string p[], lease[];
   if(StringSplit(Read("minutes.tsv"),'\t',p)!=6 || answered==p[0]) return;
   if(StringSplit(Read("session.tsv"),'\t',lease)!=2 || lease[0]!=p[1]) return;
   long now=(long)TimeGMT(), from=StringToInteger(p[3]), until=StringToInteger(p[4]);
   string s=p[2];
   if(now>StringToInteger(p[5]) || now>StringToInteger(lease[1]) ||
      (s!="EURUSD" && s!="USDCAD" && s!="XAUUSD") ||
      from%60!=0 || until%60!=0 || from>=until || until-from>14400 || until>now || from<now-259200) return;
   if(!QuoteFresh(s)) { RecoveryWait(p[0],"stale quote"); return; }
   long delta=(long)TimeCurrent()-now, offset=(long)MathRound((double)delta/900)*900;
   if(MathAbs((double)(delta-offset))>15 || MathAbs((double)offset)>50400) { RecoveryWait(p[0],"clock"); return; }
   // Never extrapolate the current broker offset across a weekend.
   if(TimeDayOfWeek((datetime)from)>TimeDayOfWeek((datetime)now) ||
      TimeDayOfWeek((datetime)from)==0 || TimeDayOfWeek((datetime)from)==6) return;
   MqlRates candles[];
   int count=CopyRates(s,PERIOD_M1,(datetime)(from+offset),(datetime)(until+offset-1),candles);
   if(count<0 || count>240) { RecoveryWait(p[0],"CopyRates",count); return; }
   if(!SeriesInfoInteger(s,PERIOD_M1,SERIES_SYNCHRONIZED)) {
      RecoveryWait(p[0],"unsynchronized",count);
      // Gateway retries on its bounded schedule. Never send unsynchronized prices.
      if(Atomic("minutes.json","{\"identity\":"+Identity()+",\"request_id\":"+Q(p[0])+
         ",\"generation\":"+IntegerToString(StringToInteger(p[1]))+",\"symbol\":"+Q(s)+
         ",\"reason\":\"unsynchronized\",\"rows\":[]}"))
         answered=p[0];
      return;
   }
   string data="";
   for(int i=0;i<count;i++) {
      long start=(long)candles[i].time-offset;
      if(start<from || start>=until || start+60>now || candles[i].low<=0) { RecoveryWait(p[0],"invalid bar",count); return; }
      data+=(data==""?"":",")+"["+IntegerToString(start*1000)+","+N(candles[i].open)+","+
         N(candles[i].high)+","+N(candles[i].low)+","+N(candles[i].close)+"]";
   }
   if(Atomic("minutes.json","{\"identity\":"+Identity()+",\"request_id\":"+Q(p[0])+
      ",\"generation\":"+IntegerToString(StringToInteger(p[1]))+",\"symbol\":"+Q(s)+",\"rows\":["+data+"]}"))
      { answered=p[0]; RecoveryWait(p[0],"answered",count); }
   else RecoveryWait(p[0],"mailbox",count);
}
