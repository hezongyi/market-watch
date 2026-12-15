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
