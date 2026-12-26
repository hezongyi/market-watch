// Broker server wall time, Sunday=0. Never infer UTC from a frozen TimeCurrent().
long sessionsNext=0;
string SessionRows(string symbol,bool trade) {
   string rows="";
   for(int day=0;day<7;day++) {
      for(uint i=0;i<=16;i++) {
         datetime from=0,to=0;
         ResetLastError();
         bool ok=trade ? SymbolInfoSessionTrade(symbol,(ENUM_DAY_OF_WEEK)day,i,from,to)
                       : SymbolInfoSessionQuote(symbol,(ENUM_DAY_OF_WEEK)day,i,from,to);
         if(!ok) {
            int code=GetLastError();
            if(code!=0 && code!=4051) return "{\"error\":"+IntegerToString(code)+"}";
            break;
         }
         if(i==16) return "{\"error\":-1}";
         if(rows!="") rows+=",";
         rows+="["+IntegerToString(day)+","+IntegerToString((long)from)+","+IntegerToString((long)to)+"]";
      }
   }
   if(rows=="") return "{\"error\":4051}";
   return "{\"rows\":["+rows+"]}";
}
void RefreshSessions() {
   if(!IsConnected() || !Bound()) {sessionsNext=0;return;}
   long now=(long)TimeGMT();
   if(now<sessionsNext && sessionsNext-now<=3600) return;
   string names[4]={"EURUSD","USDCAD","XAUUSD","BTCUSD"};
   string symbols="";
   for(int i=0;i<4;i++) {
      string s=names[i];
      if(i>0) symbols+=",";
      symbols+=Q(s)+":{\"trade\":"+SessionRows(s,true)+",\"quote\":"+SessionRows(s,false)+"}";
   }
   string body="{\"identity\":"+Identity()+",\"observed_at\":"+IntegerToString(now*1000)+",\"symbols\":{"+symbols+"}}";
   if(Atomic("sessions.json",body)) sessionsNext=now+3600;
}
