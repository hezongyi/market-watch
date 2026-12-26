// Optional read-only companion. Attach once per additional symbol on the same terminal.
#property strict
#property version "1.000"
#include "OpeningStream.mqh"
int writer=INVALID_HANDLE;
void ExportStream(bool tick) {
   SampleOpening(chartStream,tick);
   if(!chartStream.since || writer==INVALID_HANDLE) return;
   string dst=StreamPath(Symbol());
   int f=FileOpen(dst+".tmp",FILE_WRITE|FILE_BIN|FILE_ANSI);
   if(f==INVALID_HANDLE) return;
   string header=AccountServer()+"|"+Symbol()+"|"+chartStream.epoch;
   FileWriteInteger(f,StringLen(header));
   FileWriteString(f,header,StringLen(header));
   FileWriteLong(f,(long)TimeGMT());
   FileWriteLong(f,chartStream.since);
   FileWriteLong(f,chartStream.sequence);
   for(long n=MathMax(0,chartStream.sequence-MW_TAPE_SIZE);n<chartStream.sequence;n++) {
      int k=(int)(n%MW_TAPE_SIZE);
      FileWriteLong(f,chartStream.stamp[k]);
      FileWriteDouble(f,chartStream.bid[k]);
      FileWriteDouble(f,chartStream.ask[k]);
      FileWriteInteger(f,chartStream.tradable[k]?1:0);
   }
   FileWriteLong(f,chartStream.sequence);
   FileClose(f);
   FileMove(dst+".tmp",0,dst,FILE_REWRITE);
}
int OnInit() {
   if(!OpeningSymbol(Symbol()) || AccountNumber()<=0) return INIT_FAILED;
   FolderCreate("MWBridge");
   writer=FileOpen(StreamPath(Symbol())+".lock",FILE_WRITE|FILE_BIN);
   if(writer==INVALID_HANDLE || !EventSetTimer(1)) return INIT_FAILED;
   return INIT_SUCCEEDED;
}
void OnTimer(){ExportStream(false);}
void OnTick(){ExportStream(true);}
void OnDeinit(const int reason){
   EventKillTimer();
   if(writer!=INVALID_HANDLE) {FileDelete(StreamPath(Symbol()));FileClose(writer);}
}
