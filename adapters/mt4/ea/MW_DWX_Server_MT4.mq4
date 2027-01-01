// Market Watch demo bridge. Adapted from Darwinex DWX Connect's file/order model.
// Upstream ca43c7ba5c0a4dcc5d7906e68f64f5e5be56b142, BSD-3-Clause.
// Copyright (c) 2017-2021 Darwinex. See LICENSE.dwx.
// Project changes: exact demo binding, atomic snapshots, durable UUID journal,
// generation/deadline fencing, ticket preconditions, omitted protection retention.
#property strict
#property version "1.116"
#include "QuoteClock.mqh"

input string TerminalId = "SET-ISOLATED-DEMO-ID";
input string BoundBroker = "";
input string BoundServer = "";
input int BoundDemoLogin = 0;
input string BoundCurrency = "USD";
input bool PermitDemoTrades = false;
input string BoundEnvironment = "demo";
input int BoundLiveLogin = 0;
input bool PermitLiveTrades = false;
input int HistoryLimit = 1000;
string root = "MWBridge\\";
long highestGeneration = 0;

string Q(string s) {
   StringReplace(s,"\\","\\\\"); StringReplace(s,"\"","\\\"");
   StringReplace(s,"\r"," "); StringReplace(s,"\n"," "); StringReplace(s,"\t"," ");
   return "\""+s+"\"";
}
string N(double value) { return Q(DoubleToString(value,10)); }
string B(bool value) { return value ? "true" : "false"; }
string TypeName(int type) {
   switch(type) {
      case OP_BUY:return "buy"; case OP_SELL:return "sell";
      case OP_BUYLIMIT:return "buy_limit"; case OP_SELLLIMIT:return "sell_limit";
      case OP_BUYSTOP:return "buy_stop"; case OP_SELLSTOP:return "sell_stop";
   }
   return "unsupported";
}
int TypeCode(string name) {
   for(int i=0;i<6;i++) if(TypeName(i)==name) return i;
   return -1;
}
bool Bound() {
   bool live=BoundEnvironment=="live" && AccountInfoInteger(ACCOUNT_TRADE_MODE)==ACCOUNT_TRADE_MODE_REAL && AccountNumber()==BoundLiveLogin;
   bool demo=BoundEnvironment=="demo" && IsDemo() && AccountNumber()==BoundDemoLogin;
   return (demo || live) && AccountNumber()>0 && AccountCompany()==BoundBroker &&
      AccountServer()==BoundServer && (BoundCurrency=="USD" || BoundCurrency=="CHF") &&
      AccountCurrency()==BoundCurrency && TerminalId!="SET-ISOLATED-DEMO-ID";
}
bool Atomic(string name,string body) {
   int f=FileOpen(root+name+".tmp",FILE_WRITE|FILE_TXT|FILE_ANSI,0,CP_UTF8);
   if(f==INVALID_HANDLE) return false;
   bool written=FileWriteString(f,body)>0; FileFlush(f); FileClose(f);
   return written && FileMove(root+name+".tmp",0,root+name,FILE_REWRITE);
}
string Read(string name) {
   int f=FileOpen(root+name,FILE_READ|FILE_TXT|FILE_ANSI,0,CP_UTF8);
   if(f==INVALID_HANDLE) return "";
   string value=FileReadString(f); FileClose(f); return value;
}
bool Permitted() { return (BoundEnvironment=="live" ? PermitLiveTrades : PermitDemoTrades) && IsTradeAllowed(); }
string FileProtocol() { return BoundEnvironment=="live" ? "mw-mt4-live-v1" : "mw-mt4-v1"; }
string Identity() {
   return "{\"broker\":"+Q(AccountCompany())+",\"server\":"+Q(AccountServer())+
      ",\"login\":"+Q(IntegerToString(AccountNumber()))+",\"environment\":"+Q(BoundEnvironment)+",\"currency\":"+Q(AccountCurrency())+",\"terminal_id\":"+Q(TerminalId)+"}";
}
string QuoteJson(string s) {
   datetime native=(datetime)MarketInfo(s,MODE_TIME);
   return "{\"bid\":"+N(MarketInfo(s,MODE_BID))+",\"ask\":"+N(MarketInfo(s,MODE_ASK))+
      ",\"observed_at\":"+IntegerToString(QuoteObservedAt(s))+",\"broker_time\":"+Q(TimeToString(native,TIME_DATE|TIME_SECONDS))+"}";
}
// TimeCurrent is the last quote time. Quotes can be seconds apart even
// while connected. Use the same timezone grid and freshness as MinuteHistory.
bool DemoBrokerOffset(long server,long utc,long &offset) {
   long delta=server-utc;
   offset=(long)MathRound((double)delta/900)*900;
   return MathAbs((double)offset)<=50400 && MathAbs((double)(delta-offset))<=15;
}
long UtcExpirationMillis(datetime expiration) {
   if(expiration<=0) return 0;
   if(BoundEnvironment=="demo") {
      long offset;
      if(!DemoBrokerOffset((long)TimeCurrent(),(long)TimeGMT(),offset)) return 0;
      return ((long)expiration-offset)*1000;
   }
   // MT4 reports OrderExpiration in broker-server time. Map it using the
   // broker/UTC clock pair observed in the same snapshot.
   return ((long)TimeGMT()+(long)expiration-(long)TimeCurrent())*1000;
}
double UsdRate() {
   if(AccountCurrency()=="USD") return 1;
   double bid=MarketInfo("USDCHF",MODE_BID),ask=MarketInfo("USDCHF",MODE_ASK);
   if(AccountCurrency()!="CHF" || !QuoteFresh("USDCHF") || bid<=0 || ask<bid) return 0;
   return 1/bid; // USD sold at Bid funds a CHF loss: conservative USD cost.
}
double LinearSize(string s) {
   if(s!="BTCUSD" || SymbolInfoString(s,SYMBOL_CURRENCY_PROFIT)!="USD" ||
      (MarketInfo(s,MODE_PROFITCALCMODE)!=1 && MarketInfo(s,MODE_PROFITCALCMODE)!=0)) return 0;
   return MarketInfo(s,MODE_LOTSIZE);
}
double DollarTick(string s) {
   if(s=="BTCUSD") return LinearSize(s)*SymbolInfoDouble(s,SYMBOL_TRADE_TICK_SIZE);
   return MarketInfo(s,MODE_TICKVALUE)*UsdRate();
}
string RuleVersion(string s) {
   return s+":"+DoubleToString(SymbolInfoDouble(s,SYMBOL_TRADE_TICK_SIZE),8)+":"+
      DoubleToString(MarketInfo(s,MODE_LOTSTEP),4)+":"+
      IntegerToString((int)MarketInfo(s,MODE_STOPLEVEL))+":"+
      IntegerToString((int)MarketInfo(s,MODE_FREEZELEVEL))+(s=="BTCUSD"?":"+DoubleToString(LinearSize(s),8):"");
}
string Valuation() {
   string s=OrderSymbol(); TrackExposure(s);
   return ",\"valuation\":{\"bid\":"+N(MarketInfo(s,MODE_BID))+",\"ask\":"+N(MarketInfo(s,MODE_ASK))+
      ",\"tick_size\":"+N(SymbolInfoDouble(s,SYMBOL_TRADE_TICK_SIZE))+",\"tick_value\":"+N(MarketInfo(s,MODE_TICKVALUE))+
      ",\"observed_at\":"+IntegerToString(QuoteObservedAt(s))+"}";
}
string SelectedOrder(bool historical=false) {
   string status=historical ? (OrderType()<2 ? "closed":"cancelled") : (OrderType()<2 ? "position":"pending");
   return "{\"ticket\":"+Q(IntegerToString(OrderTicket()))+",\"symbol\":"+Q(OrderSymbol())+
      (StringFind(OrderComment(),"MW:")==0 ? ",\"comment\":"+Q(StringSubstr(OrderComment(),0,23)) : "")+
      ",\"order_type\":"+Q(TypeName(OrderType()))+",\"lots\":"+N(OrderLots())+
      ",\"open_price\":"+N(OrderOpenPrice())+",\"sl\":"+N(OrderStopLoss())+",\"tp\":"+N(OrderTakeProfit())+
      (status=="pending" && OrderExpiration()==0 ? ",\"gtc\":true" : "")+
      (OrderExpiration()>0 ? ",\"expiration\":"+IntegerToString(UtcExpirationMillis(OrderExpiration())) : "")+
      ",\"status\":"+Q(status)+",\"broker_time\":"+Q(TimeToString(historical ? OrderCloseTime():OrderOpenTime(),TIME_DATE|TIME_SECONDS))+
      ",\"open_time\":"+Q(TimeToString(OrderOpenTime(),TIME_DATE|TIME_SECONDS))+
      (historical ? ",\"close_time\":"+Q(TimeToString(OrderCloseTime(),TIME_DATE|TIME_SECONDS)) : "")+
      (historical && OrderType()<2 ? ",\"close_price\":"+N(OrderClosePrice()) : "")+
      (!historical && (QuoteIndex(OrderSymbol())<0 || QuoteIndex(OrderSymbol())>=3) ? Valuation() : "")+
      ",\"commission\":"+N(OrderCommission())+",\"swap\":"+N(OrderSwap())+",\"profit\":"+N(OrderProfit())+"}";
}
#include "OpeningTape.mqh"
#include "BrokerSessions.mqh"
#include "MinuteHistory.mqh"
void Publish() {
   if(!Bound()) return; // Never export a live identity as demo.
   string symbols[4]={"EURUSD","XAUUSD","USDCAD","BTCUSD"};
   TrackExposure("BTCUSD");
   string rules="[",quotes="{"; bool complete=true;
   long utc=(long)TimeGMT()*1000;
   for(int i=0;i<4;i++) {
      string s=symbols[i]; SymbolSelect(s,true);
      double point=MarketInfo(s,MODE_POINT), tick=SymbolInfoDouble(s,SYMBOL_TRADE_TICK_SIZE);
      if(s=="BTCUSD" && (LinearSize(s)<=0 || tick<=0 || MarketInfo(s,MODE_MARGINREQUIRED)<=0 ||
         MarketInfo(s,MODE_MINLOT)<=0 || MarketInfo(s,MODE_LOTSTEP)<=0 || MarketInfo(s,MODE_MAXLOT)<=0 ||
         MarketInfo(s,MODE_TICKVALUE)<=0 || MarketInfo(s,MODE_BID)<=0 || MarketInfo(s,MODE_ASK)<MarketInfo(s,MODE_BID))) continue;
      if(i>0) {rules+=",";quotes+=",";}
      rules+="{\"symbol\":"+Q(s)+(s=="BTCUSD"?",\"usd_contract_size\":"+N(LinearSize(s)):"")+",\"version\":"+Q(RuleVersion(s))+",\"tick_size\":"+N(tick)+
         ",\"tick_value\":"+N(MarketInfo(s,MODE_TICKVALUE))+",\"lot_min\":"+N(MarketInfo(s,MODE_MINLOT))+
         ",\"lot_step\":"+N(MarketInfo(s,MODE_LOTSTEP))+",\"lot_max\":"+N(MarketInfo(s,MODE_MAXLOT))+
         ",\"stop_distance\":"+N(MarketInfo(s,MODE_STOPLEVEL)*point)+",\"freeze_distance\":"+N(MarketInfo(s,MODE_FREEZELEVEL)*point)+
         ",\"margin_per_lot\":"+N(MarketInfo(s,MODE_MARGINREQUIRED))+",\"trade_allowed\":"+B(MarketInfo(s,MODE_TRADEALLOWED)>0)+"}";
      quotes+=Q(s)+":"+QuoteJson(s);
   }
   string orders="["; int total=OrdersTotal(); bool first=true;
   for(int j=0;j<total;j++) {
      if(!OrderSelect(j,SELECT_BY_POS,MODE_TRADES)) {complete=false;continue;}
      if(OrderType()>5) {complete=false;continue;}
      if(!first) orders+=","; first=false; orders+=SelectedOrder();
   }
   if(OrdersTotal()!=total) complete=false;
   string history="["; int count=0,historyTotal=OrdersHistoryTotal(); first=true;
   for(int k=historyTotal-1;k>=0 && count<HistoryLimit;k--) {
      if(!OrderSelect(k,SELECT_BY_POS,MODE_HISTORY) || OrderType()>5) continue;
      if(!first) history+=","; first=false; history+=SelectedOrder(true); count++;
   }
   static string cash="["; static int scanned=-1; static uint lastScan=0;
   static double previousBalance=0,previousCredit=0,closedNet=0;
   double balance=AccountBalance(),credit=AccountCredit();
   if(scanned!=historyTotal || previousBalance!=balance || previousCredit!=credit || GetTickCount()-lastScan>=60000) {
      cash="["; closedNet=0; bool firstCash=true,cashComplete=true;
      for(int h=historyTotal-1;h>=0;h--) {
         if(!OrderSelect(h,SELECT_BY_POS,MODE_HISTORY)) {cashComplete=false;continue;}
         if(OrderType()<=5) {
            closedNet+=OrderProfit()+OrderSwap()+OrderCommission();
            continue;
         }
         if(OrderType()!=6 && OrderType()!=7) continue; // Balance and credit operations.
         if(!firstCash) cash+=","; firstCash=false;
         cash+="{\"ticket\":"+Q(IntegerToString(OrderTicket()))+",\"amount\":"+N(OrderProfit())+
            ",\"broker_time\":"+IntegerToString((long)OrderOpenTime())+"}";
      }
      scanned=cashComplete?historyTotal:-1; previousBalance=balance; previousCredit=credit; lastScan=GetTickCount();
      if(!cashComplete) complete=false;
   }
   if(balance!=AccountBalance() || credit!=AccountCredit() || OrdersHistoryTotal()!=historyTotal) complete=false;
   Atomic("snapshot.json","{\"identity\":"+Identity()+",\"sequence\":1,\"captured_at\":"+IntegerToString(utc)+
      ",\"ea_build\":\"1.116\",\"pending_gtc_v1\":true,\"pending_modify_expiry_v1\":true,\"trend_guard_v1\":true,\"ticket_identity_v1\":true,\"pending_fill_identity_v1\":true,\"pending_expiry_v1\":true,\"split_pending_expiry_v1\":true,\"pending_expiry_receipt_v1\":true,\"broker_credit\":"+N(credit)+",\"closed_net\":"+N(closedNet)+",\"cash_operations\":"+cash+"],\"broker_clock\":"+IntegerToString((long)TimeCurrent())+",\"ea_online\":true,\"broker_online\":"+B(IsConnected())+",\"trading_allowed\":"+B(Permitted())+
      ",\"balance\":"+N(balance)+",\"equity\":"+N(AccountEquity())+",\"free_margin\":"+N(AccountFreeMargin())+
      ",\"instruments\":"+rules+"],\"quotes\":"+quotes+"},\"usd_chf_quote\":"+(AccountCurrency()=="CHF"?QuoteJson("USDCHF"):"null")+",\"orders\":"+orders+"],\"history\":"+history+
      "],\"history_from\":null,\"history_truncated\":true,\"complete\":"+B(complete)+",\"errors\":[]"+OpeningJson()+MinuteHistory(symbols)+"}");
}
void Result(string id,string hash,string state,string reason,bool verified,string order="null",string extra="",long preflightGeneration=0) {
   string refusal="";
   if(preflightGeneration>0 && !FileIsExist(root+id+".executing"))
      refusal=",\"not_submitted\":true,\"stage\":\"ea_preflight_v1\",\"generation\":"+IntegerToString(preflightGeneration);
   Atomic(id+".result.json","{\"command_id\":"+Q(id)+",\"state\":"+Q(state)+",\"evidence\":{\"intent_hash\":"+Q(hash)+
      ",\"broker_verified\":"+B(verified)+",\"journal_recovered\":true,\"reason\":"+Q(reason)+",\"order\":"+order+extra+refusal+"}}");
}
void RejectPreflight(string id,string hash,long generation,string reason) {
   Result(id,hash,"rejected",reason,false,"null","",generation);
}
bool StepValid(double amount,double step) { return step>0 && MathAbs(amount/step-MathRound(amount/step))<0.0000001; }
bool CancellationHistoryMatches(string &p[]) {
   // A delayed broker history update can resolve this exact cancellation even
   // after a restart. This path only reads facts; no quote/permission/lease is
   // needed and it must never call a trading function or guess a new ticket.
   // Older files lack the opening identity needed to recover from history.
   if(ArraySize(p)!=29 || p[0]!=FileProtocol() || p[9]!="cancel" || !Bound() ||
      p[5]!=AccountCompany() || p[6]!=AccountServer() ||
      (int)StringToInteger(p[7])!=AccountNumber() || p[8]!=TerminalId ||
      Read(p[1]+".executing")!=p[2]) return false;
   int ticket=(int)StringToInteger(p[16]); string s=p[10];
   double tick=SymbolInfoDouble(s,SYMBOL_TRADE_TICK_SIZE);
   if(tick<=0 || !OrderSelect(ticket,SELECT_BY_TICKET) || OrderTicket()!=ticket ||
      TimeToString(OrderOpenTime(),TIME_DATE|TIME_SECONDS)!=p[27] || TypeName(OrderType())!=p[28] ||
      OrderCloseTime()==0 || OrderType()<2 || OrderType()>5 || OrderSymbol()!=s ||
      MathAbs(OrderLots()-StringToDouble(p[17]))>0.00000001 ||
      MathAbs(OrderOpenPrice()-StringToDouble(p[18]))>tick/2 ||
      MathAbs(OrderStopLoss()-StringToDouble(p[19]))>tick/2 ||
      MathAbs(OrderTakeProfit()-StringToDouble(p[20]))>tick/2) return false;
   return true;
}
bool RecoverCancellation(string &p[]) {
   if(!CancellationHistoryMatches(p)) return false;
   Result(p[1],p[2],"succeeded","cancellation confirmed by broker history",true,SelectedOrder(true));
   return true;
}
// Only a broker pending type may carry the dedicated 31-field GTC policy.
// Neither a bare legacy record nor zero in its deadline slot selects this policy.
bool GtcPriceReady(string s,int type,double price,double spread,double point) {
   double bid=MarketInfo(s,MODE_BID),ask=MarketInfo(s,MODE_ASK);
   if(type<OP_BUYLIMIT || type>OP_SELLSTOP || point<=0 || price<=0 ||
      bid<=0 || ask<bid || ask-bid>spread || !QuoteFresh(s)) return false;
   bool upper=type==OP_BUYSTOP || type==OP_SELLLIMIT;
   double market=(type==OP_BUYSTOP || type==OP_BUYLIMIT)?ask:bid;
   double gap=MathMax(MarketInfo(s,MODE_STOPLEVEL),MarketInfo(s,MODE_FREEZELEVEL))*point;
   return (upper?1:-1)*(price-market)>gap;
}
void Execute() {
   string text=Read("command.tsv"); if(text=="") return;
   string p[]; int fields=StringSplit(text,'\t',p);
   if(fields!=27 && fields!=28 && fields!=29 && fields!=30 && fields!=31 && fields!=34) return;
   string id=p[1],hash=p[2];
   if(StringLen(id)!=36 || StringFind(id,"\\")>=0 || StringFind(id,"/")>=0) return;
   if(FileIsExist(root+id+".result.json")) {
      if(StringFind(Read(id+".result.json"),"\"state\":\"unknown\"")>=0) RecoverCancellation(p);
      return;
   }
   // A durable executing record survived a crash: report unknown, never call broker again.
   if(FileIsExist(root+id+".executing")) {
      if(!RecoverCancellation(p)) Result(id,hash,"unknown","execution interrupted; inspect broker facts",false);
      return;
   }
   string lease[]; StringSplit(Read("session.tsv"),'\t',lease);
   if(ArraySize(lease)!=2) return;
   long generation=StringToInteger(lease[0]);
   if(generation<highestGeneration) return;
   if(generation>highestGeneration) {
      if(!Atomic("generation.txt",IntegerToString(generation))) return;
      highestGeneration=generation;
   }
   if(p[3]!=lease[0] || (long)TimeGMT()>StringToInteger(lease[1])) return;
   bool gtc=fields==31;
   if(p[0]!=(gtc?FileProtocol()+"-gtc":FileProtocol()) || !Bound() || p[5]!=AccountCompany() || p[6]!=AccountServer() ||
      (int)StringToInteger(p[7])!=AccountNumber() || p[8]!=TerminalId) {RejectPreflight(id,hash,generation,"identity mismatch");return;}
   if((long)TimeGMT()>=StringToInteger(p[4])) {RejectPreflight(id,hash,generation,"deadline expired");return;}
   if(!Permitted() || !IsConnected()) {RejectPreflight(id,hash,generation,"terminal trade permission disabled");return;}
   string action=p[9],s=p[10]; int type=TypeCode(p[11]);
   if(p[26]=="explicit_clear_sl_demo_v1") {RejectPreflight(id,hash,generation,"stop loss required");return;}
   if(s!="EURUSD" && s!="XAUUSD" && s!="USDCAD" && s!="BTCUSD") {RejectPreflight(id,hash,generation,"symbol not allowed");return;}
   if(p[23]!=RuleVersion(s)) {RejectPreflight(id,hash,generation,"contract changed");return;}
   double bid=MarketInfo(s,MODE_BID),ask=MarketInfo(s,MODE_ASK),point=MarketInfo(s,MODE_POINT);
   double tick=SymbolInfoDouble(s,SYMBOL_TRADE_TICK_SIZE),step=MarketInfo(s,MODE_LOTSTEP),minimum=MarketInfo(s,MODE_MINLOT);
   double spread=StringToDouble(p[21]),deviation=StringToDouble(p[22]),maxLoss=StringToDouble(p[24]);
   if(spread<=0 || deviation<=0 || maxLoss<=0 ||
      (action!="cancel" && (ask<=0 || bid<=0 || ask-bid>spread || !QuoteFresh(s)))) {RejectPreflight(id,hash,generation,"quote/limits invalid");return;}
   int ticket=(int)StringToInteger(p[16]); double lots=StringToDouble(p[12]);
   double price=StringToDouble(p[13]),sl=StringToDouble(p[14]),tp=StringToDouble(p[15]);
   double originalLots=0; datetime expiry=0;
   if(gtc) {
      int requestedType=TypeCode(p[28]);
      if(p[29]!="0" || p[30]!="GTC" || requestedType<OP_BUYLIMIT || requestedType>OP_SELLSTOP ||
         (action!="open" && action!="modify") ||
         (action=="open" && (type!=requestedType || p[27]!="-" || p[16]!="")) ||
         (action=="modify" && (p[11]!="" || p[12]!="" || p[13]=="" || p[14]!="" || p[15]!="" ||
                               ticket<=0 || p[27]==""))) {
         RejectPreflight(id,hash,generation,"invalid GTC pending action");return;
      }
   } else if((action=="open")==(fields==29 || fields==30)) {RejectPreflight(id,hash,generation,"ticket identity required");return;}
   if(fields==34 && !OpeningGuard(p,type,bid,ask,deviation)) {
      RejectPreflight(id,hash,generation,"opening conditions changed");return;
   }
   if(fields==28 || (fields==34 && type>=2)) {
      long remaining=StringToInteger(p[27])-(long)TimeGMT();
      if(remaining<=0 || action!="open" || type<OP_BUYLIMIT || type>OP_SELLSTOP) {
         RejectPreflight(id,hash,generation,"invalid pending deadline");return;
      }
      if(BoundEnvironment=="demo") {
         long offset;
         if(!DemoBrokerOffset((long)TimeCurrent(),(long)TimeGMT(),offset)) {
            RejectPreflight(id,hash,generation,"broker clock unavailable");return;
         }
         expiry=(datetime)(StringToInteger(p[27])+offset);
      } else expiry=(datetime)((long)TimeCurrent()+remaining);
   }
   if(action!="open") {
      if(!OrderSelect(ticket,SELECT_BY_TICKET) || OrderCloseTime()!=0 || OrderSymbol()!=s ||
         TimeToString(OrderOpenTime(),TIME_DATE|TIME_SECONDS)!=p[27] || TypeName(OrderType())!=p[28] ||
         MathAbs(OrderLots()-StringToDouble(p[17]))>0.00000001 || MathAbs(OrderOpenPrice()-StringToDouble(p[18]))>tick/2 ||
         MathAbs(OrderStopLoss()-StringToDouble(p[19]))>tick/2 || MathAbs(OrderTakeProfit()-StringToDouble(p[20]))>tick/2) {
         RejectPreflight(id,hash,generation,"ticket precondition changed");return;
      }
      type=OrderType(); originalLots=OrderLots(); expiry=OrderExpiration();
      if(gtc && expiry!=0) {RejectPreflight(id,hash,generation,"GTC expiry changed");return;}
      if(fields==30 && (action!="modify" || type<2 || p[13]=="" || expiry<=0 ||
         StringToInteger(p[29])<=0 || UtcExpirationMillis(expiry)!=StringToInteger(p[29]))) {
         RejectPreflight(id,hash,generation,"pending expiry changed");return;
      }
      if(p[13]=="") price=OrderOpenPrice();
      if(p[14]=="") sl=OrderStopLoss();
      if(p[15]=="") tp=OrderTakeProfit();
      if((action=="cancel" && type<2) || (action=="close" && type>=2)) {RejectPreflight(id,hash,generation,"ticket kind changed");return;}
   }
   if(gtc && !GtcPriceReady(s,type,price,spread,point)) {
      RejectPreflight(id,hash,generation,"GTC target no longer on pending side");return;
   }
   if((action=="open" || action=="close") && (lots<minimum || lots>MarketInfo(s,MODE_MAXLOT) || !StepValid(lots,step))) {
      RejectPreflight(id,hash,generation,"invalid quantity");return;
   }
   if(action=="close") {
      double remainder=originalLots-lots;
      if(remainder<0 || (remainder>0.00000001 && (remainder<minimum || !StepValid(remainder,step)))) {RejectPreflight(id,hash,generation,"invalid remainder");return;}
   }
   if(action=="open" || action=="modify") {
      bool tpOnly=action=="modify" && p[13]=="" && p[14]=="" && p[15]!="" && OrderStopLoss()>0;
      double rate=tpOnly?0:DollarTick(s);
      if(!tpOnly && rate<=0) {RejectPreflight(id,hash,generation,"fresh USDCHF required for CHF risk");return;}
      if(type<0 || (price>0 && !StepValid(price,tick)) || !StepValid(sl,tick) || !StepValid(tp,tick)) {RejectPreflight(id,hash,generation,"price step");return;}
      bool buy=type==OP_BUY || type==OP_BUYLIMIT || type==OP_BUYSTOP;
      double market=buy?ask:bid,reference=type<2?(action=="modify"?(buy?bid:ask):market):price;
      double distance=MathMax(MarketInfo(s,MODE_STOPLEVEL),MarketInfo(s,MODE_FREEZELEVEL))*point;
      if(action=="open" && type<2 && MathAbs(price-market)>deviation) {RejectPreflight(id,hash,generation,"deviation");return;}
      if(sl<=0) {RejectPreflight(id,hash,generation,"SL required");return;}
      double slGap=buy?reference-sl:sl-reference,tpGap=buy?tp-reference:reference-tp;
      if(slGap<=0 || slGap<distance || (tp>0 && (tpGap<=0 || tpGap<distance))) {RejectPreflight(id,hash,generation,"protection distance");return;}
      double riskDistance=action=="open"?MathAbs(reference-sl):MathMax(0,((type>=2?price:OrderOpenPrice())-sl)*(buy?1:-1));
      if(fields==34 && type<2) riskDistance+=deviation;
      double risk=riskDistance/tick*(action=="open"?lots:originalLots)*rate;
      bool tightenOnly=action=="modify" && p[13]=="" && p[15]=="" && p[14]!="" &&
         OrderStopLoss()>0 && (sl-OrderStopLoss())*(buy?1:-1)>0;
      if(!tpOnly && !tightenOnly && risk>maxLoss) {RejectPreflight(id,hash,generation,"risk limit");return;}
      double accountLimit=StringToDouble(p[25]),totalRisk=risk;
      if(accountLimit<=0 || sl<=0) {RejectPreflight(id,hash,generation,"account risk unknown");return;}
      bool repair=action=="modify" && p[13]=="" && p[14]!="" &&
         (OrderStopLoss()<=0 || (sl-OrderStopLoss())*(buy?1:-1)>0);
      for(int position=0;!tpOnly && position<OrdersTotal();position++) {
         if(!OrderSelect(position,SELECT_BY_POS,MODE_TRADES)) {RejectPreflight(id,hash,generation,"account traversal failed");return;}
         if(action=="modify" && OrderTicket()==ticket) continue;
         string otherSymbol=OrderSymbol();
         double otherTick=SymbolInfoDouble(otherSymbol,SYMBOL_TRADE_TICK_SIZE);
         double otherValue=DollarTick(otherSymbol);
         if(repair && (otherTick<=0 || otherValue<=0 || OrderStopLoss()<=0)) continue;
         if(OrderType()>5 || otherTick<=0 || otherValue<=0 || OrderStopLoss()<=0) {RejectPreflight(id,hash,generation,"account risk unknown");return;}
         bool otherBuy=OrderType()==OP_BUY || OrderType()==OP_BUYLIMIT || OrderType()==OP_BUYSTOP;
         totalRisk+=MathMax(0,(OrderOpenPrice()-OrderStopLoss())*(otherBuy?1:-1))/otherTick*otherValue*OrderLots();
      }
      if(!tpOnly && !tightenOnly && totalRisk>accountLimit) {RejectPreflight(id,hash,generation,"account risk limit");return;}
      // Account traversal changes MT4's selected order; restore the target.
      if(action=="modify" && !OrderSelect(ticket,SELECT_BY_TICKET)) {RejectPreflight(id,hash,generation,"target vanished");return;}
      if(action=="open" && type<2) price=market;
   }
   // Must be flushed before the first and only broker call for this UUID.
   if((long)TimeGMT()>=StringToInteger(p[4])) {RejectPreflight(id,hash,generation,"deadline expired");return;}
   if(!Atomic(id+".executing",hash)) return;
   if(fields==34 && type<2) {
      RefreshRates();
      double finalBid=MarketInfo(s,MODE_BID),finalAsk=MarketInfo(s,MODE_ASK);
      if(!Permitted() || !IsConnected() || !QuoteFresh(s) || (long)TimeGMT()>=StringToInteger(p[4]) ||
         bid!=finalBid || ask!=finalAsk || !OpeningGuard(p,type,finalBid,finalAsk,deviation)) {
         Result(id,hash,"rejected","final execution guard changed",false);return;
      }
   }
   if(gtc) {
      RefreshRates();
      if(!Permitted() || !IsConnected() || !GtcPriceReady(s,type,price,spread,point) ||
         (long)TimeGMT()>=StringToInteger(p[4])) {
         Result(id,hash,"rejected","GTC final execution guard changed",false);return;
      }
   }
   if(action=="modify" && type>=2 && p[13]!="") {
      RefreshRates();
      bool upper=type==OP_BUYSTOP || type==OP_SELLLIMIT;
      double lastMarket=MarketInfo(s,(type==OP_BUYSTOP || type==OP_BUYLIMIT)?MODE_ASK:MODE_BID);
      double freeze=MarketInfo(s,MODE_FREEZELEVEL)*point;
      double minimumGap=MathMax(freeze,MarketInfo(s,MODE_STOPLEVEL)*point);
      if(!OrderSelect(ticket,SELECT_BY_TICKET) || OrderType()!=type || OrderCloseTime()!=0 ||
         (gtc && (OrderExpiration()!=0 || TimeToString(OrderOpenTime(),TIME_DATE|TIME_SECONDS)!=p[27])) ||
         OrderExpiration()!=expiry || (fields==30 && UtcExpirationMillis(expiry)!=StringToInteger(p[29])) || OrderSymbol()!=s || OrderLots()!=originalLots ||
         MathAbs(OrderOpenPrice()-StringToDouble(p[18]))>tick/2 ||
         MathAbs(OrderStopLoss()-StringToDouble(p[19]))>tick/2 ||
         MathAbs(OrderTakeProfit()-StringToDouble(p[20]))>tick/2 ||
         !QuoteFresh(s) || lastMarket<=0 || (long)TimeGMT()>=StringToInteger(p[4]) ||
         (upper?1:-1)*(OrderOpenPrice()-lastMarket)<=freeze ||
         (upper?1:-1)*(price-lastMarket)<=minimumGap) {
         Result(id,hash,"rejected","pending reprice precondition changed",false);return;
      }
   }
   int slip=(int)MathFloor(deviation/point),error=0; bool ok=false;
   ResetLastError();
   if(action=="open") {ticket=OrderSend(s,type,lots,price,slip,sl,tp,"MW:"+StringSubstr(id,0,20),0,expiry);ok=ticket>=0;}
   else if(action=="modify") ok=OrderModify(ticket,price,sl,tp,expiry);
   else if(action=="cancel") ok=OrderDelete(ticket);
   else if(action=="close") ok=OrderClose(ticket,lots,type==OP_BUY?bid:ask,slip);
   error=GetLastError();
   if(!ok) {
      string state=(error==128 || error==6 || error==4 || error==137 || action=="")?"unknown":"rejected";
      Result(id,hash,state,"MT4 error "+IntegerToString(error),false);return;
   }
   // Broker calls can return before the terminal's selected-order cache catches
   // up (observed on a real Demo cancellation). Only refresh facts here; never
   // repeat the broker call. A crash still leaves .executing and becomes unknown.
   bool confirmed=false;
   for(int observation=0;observation<50 && !IsStopped();observation++) {
      if(OrderSelect(ticket,SELECT_BY_TICKET)) {
         bool historical=OrderCloseTime()!=0;
         if(action=="cancel") confirmed=historical && OrderType()>=2;
         else if(action=="close") {
            if(lots<originalLots-0.00000001)
               confirmed=!historical && MathAbs(OrderLots()-(originalLots-lots))<0.00000001;
            else confirmed=historical && OrderType()<2 && MathAbs(OrderLots()-lots)<0.00000001;
         } else confirmed=!historical && OrderType()==type && MathAbs(OrderLots()-lots)<0.00000001;
         if(action=="modify") confirmed=!historical && OrderType()==type &&
            MathAbs(OrderStopLoss()-sl)<tick/2 && MathAbs(OrderTakeProfit()-tp)<tick/2 &&
            (type<2 || MathAbs(OrderOpenPrice()-price)<tick/2);
         // Activation between OrderSend and the first read must retain the opening UUID.
         if(action=="open" && type>=OP_BUYLIMIT && !historical && OrderType()<2) {
            int side=(type==OP_BUYLIMIT || type==OP_BUYSTOP)?OP_BUY:OP_SELL;
            confirmed=OrderType()==side && OrderSymbol()==s && MathAbs(OrderLots()-lots)<0.00000001 &&
               StringSubstr(OrderComment(),0,23)=="MW:"+StringSubstr(id,0,20);
         }
         if(confirmed && gtc && OrderType()>=OP_BUYLIMIT && OrderExpiration()!=0) {
            Result(id,hash,"unknown","broker imposed expiry on GTC order",false,SelectedOrder());return;
         }
         if(confirmed) break;
      }
      Sleep(100);
   }
   if(!confirmed) {Result(id,hash,"unknown","broker accepted; final ticket facts not confirmed",false);return;}
   if(action=="close" && lots<originalLots-0.00000001) {
      if(OrderCloseTime()==0 && MathAbs(OrderLots()-(originalLots-lots))<0.00000001) {
         Result(id,hash,"succeeded","partial close",true,SelectedOrder(),",\"closed_lots\":"+N(lots)+",\"remaining_ticket\":"+Q(IntegerToString(ticket))+",\"remaining_order\":"+SelectedOrder());
      } else Result(id,hash,"unknown","partial close changed ticket; explicit broker linkage required",false);
      return;
   }
   Result(id,hash,"succeeded","broker confirmed",true,SelectedOrder(OrderCloseTime()!=0));
}
int OnInit() {
   if(!Bound()) {Print("Market Watch: exact isolated demo binding required");return INIT_FAILED;}
   FolderCreate("MWBridge"); highestGeneration=StringToInteger(Read("generation.txt")); EventSetTimer(1); return INIT_SUCCEEDED;
}
void OnDeinit(const int reason) {EventKillTimer();} // Never reset/delete journals.
void OnTimer() {OpeningObserve(false);ObserveBrokerQuotes();Publish();Execute();Publish();RecoverMinutes();RefreshSessions();}
void OnTick() {OpeningObserve(true);ObserveBrokerQuotes(Symbol());} // Execution still uses the timer/file protocol.
