#property strict
#property version "1.00"
// A tick-independent native self-test EA. It never calls a trading function.
#include "..\QuoteClock.mqh"
int checks=0,failed=0;
string failures="";
void Check(string name,bool ok) {
   checks++;
   if(!ok) { failed++; if(failures!="")failures+=","; failures+="\""+name+"\""; }
}
int OnInit() {
   ObserveQuote(0,100,1.1,1.2,100000,1000);
   Check("startup_cache",!QuoteFreshAt(0,100000,1000));
   ObserveQuote(0,101,1.1,1.2,101000,2000);
   Check("new_broker_tick",QuoteFreshAt(0,101000,2000));
   Check("fresh_boundary",QuoteFreshAt(0,116000,17000));
   Check("utc_expiry",!QuoteFreshAt(0,116001,17000));
   ObserveQuote(0,101,1.1,1.2,121000,22000);
   Check("weekend_timer",!QuoteFreshAt(0,121000,22000));
   Check("backward_wall_clock",!QuoteFreshAt(0,100000,22000));
   ObserveQuote(1,0,0,0,100000,1000);
   ObserveQuote(1,100,2,3,101000,2000);
   Check("late_cache_load",!QuoteFreshAt(1,101000,2000));
   ObserveQuote(1,100,2,3,102000,3000,true);
   Check("actual_same_price_tick",QuoteFreshAt(1,102000,3000));
   ObserveQuote(2,100,1,2,100000,4294967000);
   ObserveQuote(2,101,1,2,101000,4294967100);
   Check("monotonic_wrap",QuoteFreshAt(2,101500,100));
   Check("monotonic_expiry",!QuoteFreshAt(2,102000,20000));
   ObserveQuote(3,100,1,2,100000,1000,true);
   ObserveQuote(3,100,0,0,101000,2000);
   Check("invalid_quote_invalidates",!QuoteFreshAt(3,101000,2000));
   ObserveQuote(3,100,1,2,102000,3000);
   Check("valid_cache_after_invalid",!QuoteFreshAt(3,102000,3000));
   ObserveQuote(3,101,1,2,103000,4000);
   Check("new_tick_after_invalid",QuoteFreshAt(3,103000,4000));
   Check("unknown_symbol",QuoteIndex("UNKNOWN")==-1 && !QuoteFreshAt(-1,101000,2000));
   string result="{\"suite\":\"quote-clock-v1\",\"checks\":"+IntegerToString(checks)+
      ",\"failed\":"+IntegerToString(failed)+",\"failures\":["+failures+
      "],\"executed_at\":"+IntegerToString((long)TimeGMT())+"}";
   int f=FileOpen("MWBridge\\quote-clock-test.json",FILE_WRITE|FILE_TXT|FILE_ANSI,0,CP_UTF8);
   if(f==INVALID_HANDLE) return INIT_FAILED;
   FileWriteString(f,result);FileFlush(f);FileClose(f);
   Print(result);
   return failed==0 ? INIT_SUCCEEDED : INIT_FAILED;
}
