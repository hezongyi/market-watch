// Read-only native integration checks against this task's cancelled Demo ticket.
// Reuses exact chart binding, requires PermitDemoTrades=false, never calls Execute.
#define OnInit BridgeOnInit
#define OnDeinit BridgeOnDeinit
#define OnTimer BridgeOnTimer
#define OnTick BridgeOnTick
#include "..\MW_DWX_Server_MT4.mq4"
#undef OnInit
#undef OnDeinit
#undef OnTimer
#undef OnTick
int checks=0,failed=0;
void Check(bool passed) {checks++;if(!passed) failed++;}
int OnInit() {
   if(!Bound() || PermitDemoTrades) return INIT_FAILED;
   string p[];if(StringSplit(Read("command.tsv"),'\t',p)!=29 || p[9]!="cancel") return INIT_FAILED;
   // The positive case reads actual broker history, including the persisted
   // execution hash; negative cases must not accept a related-looking record.
   Check(CancellationHistoryMatches(p));
   string value=p[17];p[17]=DoubleToString(StringToDouble(value)+1,2);
   Check(!CancellationHistoryMatches(p));p[17]=value;
   value=p[2];p[2]="wrong-hash";Check(!CancellationHistoryMatches(p));p[2]=value;
   value=p[5];p[5]="wrong-broker";Check(!CancellationHistoryMatches(p));p[5]=value;
   value=p[16];p[16]="1";Check(!CancellationHistoryMatches(p));p[16]=value;
   value=p[27];p[27]="other";Check(!CancellationHistoryMatches(p));p[27]=value;
   value=p[28];p[28]="other";Check(!CancellationHistoryMatches(p));p[28]=value;
   p[9]="close";Check(!CancellationHistoryMatches(p));p[9]="cancel";
   ArrayResize(p,27);Check(!CancellationHistoryMatches(p));
   Atomic("cancellation-history-test.json","{\"suite\":\"cancellation-history-v1\",\"checks\":"+
      IntegerToString(checks)+",\"failed\":"+IntegerToString(failed)+",\"at\":"+
      IntegerToString((long)TimeGMT()*1000)+",\"trading_enabled\":false}");
   return INIT_SUCCEEDED;
}
