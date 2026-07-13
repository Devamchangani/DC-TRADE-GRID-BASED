//+------------------------------------------------------------------+
//|  DC_Trade_EA.mq5                                                  |
//|  DC TRADE — bidirectional linear-lot grid                        |
//|  Same entry/profit logic as the Python bot, PLUS loss control:   |
//|    - per-side loss stop (close one side at a capped loss)         |
//|    - cooldown after a stop (don't re-enter into the same trend)   |
//|    - equity floor (flatten this symbol if equity drops too far)   |
//|  Attach to ONE chart per symbol. Configure inputs below.          |
//+------------------------------------------------------------------+
#property copyright "DC TRADE"
#property version   "2.0"
#property strict

#include <Trade\Trade.mqh>
CTrade trade;

// === Grid / entry (UNCHANGED logic) ===
input double  BaseLot         = 0.02;    // L0 lot
input double  LotStep         = 0.02;    // linear lot increase per level
input int     MaxLevels       = 8;       // max levels per side (lowered from 14 to cap exposure)
input int     GridStepPts     = 180;     // points to add next level
input bool    TradeBuySide    = true;
input bool    TradeSellSide   = true;

// === Profit exit (UNCHANGED) ===
input bool    UseMoneyTP      = true;    // close side when net floating profit >= target
input double  ProfitPer001Lot = 3.0;     // target profit per 0.01 lot (account currency)
input int     TakeProfitPts   = 600;     // basket TP if UseMoneyTP = false

// === Loss management (NEW) ===
input bool    UseSideStop     = true;    // close a side if its floating loss is too big
input double  MaxLossPerSide  = 5000.0;  // max loss (account currency) allowed on ONE side
input int     CooldownSeconds = 3600;    // wait this long before re-seeding a side after a stop
input bool    UseEquityFloor  = true;    // flatten this symbol if equity drops too far
input double  EquityFloorPct  = 70.0;    // equity floor as % of balance (account-wide trigger)

// === Misc ===
input int     MagicBase       = 159887200; // magic_base+1 = BUY, +2 = SELL
input bool    EnableTrading    = true;    // false = dry-run (log only)

// cooldown clocks (per side)
datetime g_cooldownBuy  = 0;
datetime g_cooldownSell = 0;

//+------------------------------------------------------------------+
int OnInit()
  {
   PrintFormat("DC TRADE EA init for %s (magic base=%d, maxLoss/side=%.2f, cooldown=%ds)",
               Symbol(), MagicBase, MaxLossPerSide, CooldownSeconds);
   return(INIT_SUCCEEDED);
  }

struct SideState
  {
   int    count;
   double vol_sum;
   double wap;
   double last_price;
   double float_pl;
  };

void NormalizeLot(double &lot)
  {
   double vmin = SymbolInfoDouble(Symbol(), SYMBOL_VOLUME_MIN);
   double vstep = SymbolInfoDouble(Symbol(), SYMBOL_VOLUME_STEP);
   double vmax = SymbolInfoDouble(Symbol(), SYMBOL_VOLUME_MAX);
   if(vmin<=0.0) vmin = 0.01;
   if(vstep<=0.0) vstep = 0.01;
   if(vmax<=0.0) vmax = lot;
   if(lot < vmin) lot = vmin;
   double steps = MathRound(lot / vstep);
   lot = steps * vstep;
   if(lot > vmax) lot = vmax;
   lot = NormalizeDouble(lot, 8);
  }

double LotForLevel(int level)
  {
   double lot = BaseLot + LotStep * level;
   NormalizeLot(lot);
   return(lot);
  }

void GatherPositions(ulong magic, bool is_buy, SideState &s)
  {
   s.count=0; s.vol_sum=0.0; s.wap=0.0; s.last_price=0.0; s.float_pl=0.0;
   int total = PositionsTotal();
   datetime newest = 0;
   double pv = 0.0;
   for(int i=0;i<total;i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket==0) continue;
      if(!PositionSelectByTicket(ticket)) continue;
      if(PositionGetString(POSITION_SYMBOL) != Symbol()) continue;
      long ptype = PositionGetInteger(POSITION_TYPE);
      long mag   = PositionGetInteger(POSITION_MAGIC);
      if(mag != (long)magic) continue;
      bool match = (is_buy && ptype==POSITION_TYPE_BUY) || (!is_buy && ptype==POSITION_TYPE_SELL);
      if(!match) continue;
      double vol = PositionGetDouble(POSITION_VOLUME);
      double po  = PositionGetDouble(POSITION_PRICE_OPEN);
      s.count++; s.vol_sum += vol; pv += po*vol;
      s.float_pl += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
      datetime ot = (datetime)PositionGetInteger(POSITION_TIME);
      if(ot >= newest){ newest = ot; s.last_price = po; }
     }
   if(s.vol_sum > 0.0) s.wap = pv / s.vol_sum;
  }

bool MarketOrder(bool is_buy, double volume, ulong magic, string comment)
  {
   if(!EnableTrading){ PrintFormat("[DRY] %s %s vol=%.2f", Symbol(), comment, volume); return(true); }
   MqlTradeRequest req; MqlTradeResult res; ZeroMemory(req); ZeroMemory(res);
   double price = is_buy ? SymbolInfoDouble(Symbol(), SYMBOL_ASK) : SymbolInfoDouble(Symbol(), SYMBOL_BID);
   req.action=TRADE_ACTION_DEAL; req.symbol=Symbol(); req.volume=volume;
   req.type = is_buy ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   req.price=price; req.deviation=20; req.magic=(int)magic; req.comment=comment;
   req.type_filling=ORDER_FILLING_FOK; req.type_time=ORDER_TIME_GTC;
   if(!OrderSend(req,res)){ PrintFormat("[ORDER] %s FAILED send()", comment); return(false); }
   if(res.retcode!=TRADE_RETCODE_DONE){ PrintFormat("[ORDER] %s FAILED: %d %s", comment, res.retcode, res.comment); return(false); }
   PrintFormat("[ORDER] %s -> done ticket=%d", comment, res.order);
   return(true);
  }

bool ClosePositionByTicket(ulong ticket)
  {
   if(!PositionSelectByTicket(ticket)) return(false);
   string sym = PositionGetString(POSITION_SYMBOL);
   double vol = PositionGetDouble(POSITION_VOLUME);
   long ptype = PositionGetInteger(POSITION_TYPE);
   if(!EnableTrading){ PrintFormat("[DRY] close pos %d vol=%.2f", ticket, vol); return(true); }
   double price = (ptype==POSITION_TYPE_BUY) ? SymbolInfoDouble(sym,SYMBOL_BID) : SymbolInfoDouble(sym,SYMBOL_ASK);
   MqlTradeRequest req; MqlTradeResult res; ZeroMemory(req); ZeroMemory(res);
   req.action=TRADE_ACTION_DEAL; req.symbol=sym; req.volume=vol;
   req.type = (ptype==POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
   req.price=price; req.position=ticket; req.deviation=20;
   req.type_time=ORDER_TIME_GTC; req.type_filling=ORDER_FILLING_FOK; req.comment="dc close";
   if(!OrderSend(req,res)){ PrintFormat("[ORDER] close %d FAILED send()", ticket); return(false); }
   if(res.retcode!=TRADE_RETCODE_DONE){ PrintFormat("[ORDER] close %d FAILED: %d %s", ticket, res.retcode, res.comment); return(false); }
   return(true);
  }

void CloseBasket(ulong magic)
  {
   ulong tickets[]; ArrayResize(tickets,0);
   int total = PositionsTotal();
   for(int i=0;i<total;i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket==0) continue;
      if(!PositionSelectByTicket(ticket)) continue;
      if(PositionGetString(POSITION_SYMBOL) != Symbol()) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != magic) continue;
      ArrayResize(tickets,ArraySize(tickets)+1);
      tickets[ArraySize(tickets)-1] = ticket;
     }
   for(int i=0;i<ArraySize(tickets);i++) ClosePositionByTicket(tickets[i]);
  }

bool ShouldCloseSide(SideState &st, bool is_buy, double point)
  {
   if(UseMoneyTP)
     {
      double target = ProfitPer001Lot * (st.vol_sum / 0.01);
      return st.float_pl >= target;
     }
   double tp = TakeProfitPts * point;
   double bid = SymbolInfoDouble(Symbol(), SYMBOL_BID);
   double ask = SymbolInfoDouble(Symbol(), SYMBOL_ASK);
   if(is_buy) return bid >= st.wap + tp;
   return ask <= st.wap - tp;
  }

// NEW: per-side loss stop
bool ShouldStopLossSide(SideState &st)
  {
   if(!UseSideStop) return(false);
   if(MaxLossPerSide <= 0.0) return(false);
   return st.float_pl <= -MathAbs(MaxLossPerSide);
  }

bool ShouldAddLevel(SideState &st, bool is_buy, double point)
  {
   if(st.count==0) return(false);
   double step = GridStepPts * point;
   double bid = SymbolInfoDouble(Symbol(), SYMBOL_BID);
   double ask = SymbolInfoDouble(Symbol(), SYMBOL_ASK);
   if(is_buy) return ask <= st.last_price - step;
   return bid >= st.last_price + step;
  }

bool InCooldown(bool is_buy)
  {
   datetime until = is_buy ? g_cooldownBuy : g_cooldownSell;
   return TimeCurrent() < until;
  }
void StartCooldown(bool is_buy)
  {
   datetime until = TimeCurrent() + CooldownSeconds;
   if(is_buy) g_cooldownBuy = until; else g_cooldownSell = until;
  }

// equity floor: account-wide trigger; this EA flattens only THIS symbol's baskets
bool EquityFloorBreached()
  {
   if(!UseEquityFloor) return(false);
   double bal = AccountInfoDouble(ACCOUNT_BALANCE);
   double eq  = AccountInfoDouble(ACCOUNT_EQUITY);
   if(bal <= 0.0) return(false);
   return eq < bal * EquityFloorPct / 100.0;
  }

void ManageSide(bool is_buy, double point)
  {
   ulong magic = (ulong)(is_buy ? MagicBase+1 : MagicBase+2);
   SideState st; GatherPositions(magic, is_buy, st);
   string side = is_buy ? "BUY" : "SELL";
   bool allow = is_buy ? TradeBuySide : TradeSellSide;

   // 1) seed L0 (respect cooldown after a stop)
   if(st.count==0)
     {
      if(!allow) return;
      if(InCooldown(is_buy)) return;
      double lot = LotForLevel(0);
      PrintFormat("%s %s: SEED L0 lot=%.2f", Symbol(), side, lot);
      MarketOrder(is_buy, lot, magic, side+" L0");
      return;
     }

   // 2) profit close (UNCHANGED, highest priority)
   if(ShouldCloseSide(st, is_buy, point))
     {
      PrintFormat("%s %s: CLOSE basket n=%d floatPL=%.2f", Symbol(), side, st.count, st.float_pl);
      CloseBasket(magic);
      return;
     }

   // 3) NEW: per-side loss stop + cooldown
   if(ShouldStopLossSide(st))
     {
      PrintFormat("%s %s: STOP-LOSS basket n=%d floatPL=%.2f -> close + cooldown",
                  Symbol(), side, st.count, st.float_pl);
      CloseBasket(magic);
      StartCooldown(is_buy);
      return;
     }

   // 4) average down (UNCHANGED)
   if(ShouldAddLevel(st, is_buy, point) && st.count < MaxLevels)
     {
      double lot = LotForLevel(st.count);
      PrintFormat("%s %s: ADD L%d lot=%.2f (wap=%.2f floatPL=%.2f)",
                  Symbol(), side, st.count, lot, st.wap, st.float_pl);
      MarketOrder(is_buy, lot, magic, StringFormat("%s L%d", side, st.count));
     }
  }

void OnTick()
  {
   double point = SymbolInfoDouble(Symbol(), SYMBOL_POINT);

   // 0) account equity floor — flatten this symbol's baskets first
   if(EquityFloorBreached())
     {
      static datetime lastFloorLog = 0;
      if(TimeCurrent() - lastFloorLog > 5)
        { PrintFormat("%s EQUITY FLOOR breached -> flatten symbol baskets", Symbol()); lastFloorLog = TimeCurrent(); }
      CloseBasket((ulong)(MagicBase+1));
      CloseBasket((ulong)(MagicBase+2));
      return;
     }

   ManageSide(true,  point);   // BUY side
   ManageSide(false, point);   // SELL side
  }
//+------------------------------------------------------------------+
