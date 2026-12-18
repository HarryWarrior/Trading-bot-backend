//+------------------------------------------------------------------+
//| TradingJournalBridge.mq5                                         |
//| Pushes raw MT5 deals and a heartbeat to the mt5-bridge API.      |
//|                                                                  |
//| Written from scratch on native WebRequest (no DLL). See          |
//| docs/integrations/README.md (spec 002, Task 1 verdict).          |
//|                                                                  |
//| REQUIRED USER STEP: add the ApiUrl origin (for example           |
//| https://api.example.com) to Tools > Options > Expert Advisors >  |
//| "Allow WebRequest for listed URL". Without it every request      |
//| fails with "URL not allowed" and the EA shows an Alert.          |
//|                                                                  |
//| Contract (kept in sync by tests/unit/test_ea_contract.py):       |
//|  POST /api/v1/mt5-bridge/ingest/heartbeat  (sent first in OnInit |
//|       and every 60 s; only the heartbeat creates the account)    |
//|  POST /api/v1/mt5-bridge/ingest/deals      (<= 200 raw deals)    |
//|  Headers: Content-Type: application/json, Authorization: Bearer  |
//|  Times: UTC ISO "YYYY-MM-DDTHH:MM:SSZ"; decimals as JSON strings |
//|  Answers: 2xx done; 401 stop and ask for a new token;            |
//|  503/5xx/408/429/network: keep queued, retry with exponential    |
//|  backoff capped at 5 min; any other 4xx: drop the batch and log. |
//|                                                                  |
//| The token is never printed, alerted, commented or written to a   |
//| file. It only travels in the request header.                     |
//+------------------------------------------------------------------+
#property copyright   "Trading Journal"
#property version     "2.10"
#property description "MT5 bridge EA: deals, multi-TF market bars/quotes, open positions, demo-locked commands (spec 016)."

//--- inputs
input string ApiUrl                    = "";         // API origin only, e.g. https://api.example.com (no path)
input string IngestToken               = "";         // Ingest token created in the web app (shown once)
input bool   AutoServerOffset          = true;       // Detect broker server time offset to UTC
input int    ServerUtcOffsetMinutes    = 0;          // Used only when AutoServerOffset = false
input string StreamSymbols             = "";         // Comma-separated symbols (empty = chart symbol)
input ENUM_TIMEFRAMES StreamTimeframe  = PERIOD_M15; // Primary candle timeframe streamed
input string StreamTimeframes          = "";         // Optional comma-separated TFs (e.g. M15,H1); empty = StreamTimeframe
input bool   EnableOrderExecution      = false;      // Legacy opt-in for non-demo/real accounts
input bool   AllowDemoExecution        = true;       // Allow bridge commands on MT5 Demo accounts out of the box
input bool   AllowRealAccountExecution = false;      // Hard lock against Real account execution
input string BrokerTimezone            = "";         // Optional e.g. America/New_York+7
input int    BackfillBars              = 2000;       // Initial closed candles backfilled per symbol on startup (0 = disabled)

//--- contract constants (must match the bridge; checked by test_ea_contract.py)
#define DEALS_PATH            "/api/v1/mt5-bridge/ingest/deals"
#define HEARTBEAT_PATH        "/api/v1/mt5-bridge/ingest/heartbeat"
#define MARKET_PATH           "/api/v1/mt5-bridge/ingest/market"
#define POSITIONS_PATH        "/api/v1/mt5-bridge/ingest/positions"
#define COMMANDS_NEXT_PATH    "/api/v1/mt5-bridge/commands/next"
#define COMMANDS_ACK_PREFIX   "/api/v1/mt5-bridge/commands/"
#define BATCH_SIZE            200
#define CANDLE_BATCH_SIZE     200
#define MAX_BACKFILL_BARS     10000
#define HEARTBEAT_SECONDS     60
#define IDLE_COMMAND_POLL_SECONDS 5
#define ARMED_POLL_SECONDS    2

//--- local tuning
#define HTTP_TIMEOUT_MS       15000      // per request
#define BACKOFF_BASE_SECONDS  60         // first retry delay; doubles per failure
#define BACKOFF_CAP_SECONDS   300        // 5 minutes
#define MAX_BATCHES_PER_FLUSH 25         // keeps one flush short; the rest goes on the next timer
#define STATE_FOLDER          "TradingJournalBridge"   // under <data folder>\MQL5\Files
#define OFFSET_STEP_SECONDS   1800       // broker offsets are whole or half hours
#define SCAN_OVERLAP_SECONDS  300        // re-read the last 5 min of history on every scan
#define STARTUP_RESCAN_SECONDS 259200    // 3 days re-read on every start (duplicates are harmless)
#define MAX_COMMENT_CHARS     256        // bridge DealIn.comment max_length
#define MAX_SYMBOL_CHARS      64         // bridge DealIn.symbol max_length

enum SendOutcome
  {
   SEND_OK,            // accepted
   SEND_RETRY,         // keep the data and retry later
   SEND_DROP,          // can never be accepted: drop it
   SEND_UNAUTHORIZED   // token unknown or revoked: stop
  };

//--- state (reset in OnInit: globals survive a parameter change)
string   g_base_url = "";
string   g_headers = "";          // holds the token: never print, alert, comment or persist it
long     g_login = 0;
string   g_server = "";
string   g_queue_file = "";
string   g_hwm_name = "";
bool     g_started = false;
bool     g_stopped = false;
bool     g_heartbeat_ok = false;   // backfill and flushing wait for one accepted heartbeat
bool     g_candles_backfilled = false;
bool     g_url_alerted = false;
int      g_failures = 0;
datetime g_next_retry = 0;        // local PC time
datetime g_hwm_time = 0;          // newest queued deal time (broker server time)
ulong    g_recent_tickets[];      // tickets queued within the scan overlap window
datetime g_recent_times[];
int      g_recent_count = 0;
int      g_poll_seconds = IDLE_COMMAND_POLL_SECONDS;
datetime g_last_heartbeat_local = 0;
datetime g_last_sync_local = 0;
string   g_processed_cmd_ids[128];
int      g_processed_cmd_idx = 0;

//+------------------------------------------------------------------+
//| Small string helpers                                             |
//+------------------------------------------------------------------+
string TrimText(const string text)
  {
   int start = 0;
   int end = StringLen(text);
   while(start < end)
     {
      ushort c = StringGetCharacter(text, start);
      if(c > 32 && c != 0xFEFF)
         break;
      start++;
     }
   while(end > start && StringGetCharacter(text, end - 1) <= 32)
      end--;
   return StringSubstr(text, start, end - start);
  }

bool HasControlOrSpace(const string text)
  {
   int n = StringLen(text);
   for(int i = 0; i < n; i++)
      if(StringGetCharacter(text, i) <= 32)
         return true;
   return false;
  }

// Characters safe in a file name and a terminal global variable name.
string SanitizeName(const string text, const int max_chars)
  {
   string out = "";
   int n = StringLen(text);
   for(int i = 0; i < n && StringLen(out) < max_chars; i++)
     {
      ushort c = StringGetCharacter(text, i);
      bool ok = (c >= 48 && c <= 57) || (c >= 65 && c <= 90) || (c >= 97 && c <= 122) || c == 45 || c == 46;
      out += ok ? ShortToString(c) : "_";
     }
   return out;
  }

string UrlEncode(const string text)
  {
   uchar bytes[];
   int len = StringToCharArray(text, bytes, 0, WHOLE_ARRAY, CP_UTF8);
   string out = "";
   for(int i = 0; i < len; i++)
     {
      uchar c = bytes[i];
      if(c == 0)
         break;
      bool unreserved = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                        (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' || c == '~';
      if(unreserved)
         out += ShortToString((ushort)c);
      else
         out += StringFormat("%%%02X", (int)c);
     }
   return out;
  }

//+------------------------------------------------------------------+
//| Minimal JSON serializer (flat payloads only)                     |
//+------------------------------------------------------------------+
string JsonEscape(const string text)
  {
   string out = "";
   int n = StringLen(text);
   for(int i = 0; i < n; i++)
     {
      ushort c = StringGetCharacter(text, i);
      if(c == 34)
         out += "\\\"";
      else if(c == 92)
         out += "\\\\";
      else if(c == 10)
         out += "\\n";
      else if(c == 13)
         out += "\\r";
      else if(c == 9)
         out += "\\t";
      else if(c < 32)
         out += StringFormat("\\u%04X", (int)c);
      else
         out += ShortToString(c);
     }
   return out;
  }

string JsonString(const string text)
  {
   return "\"" + JsonEscape(text) + "\"";
  }

// Decimal as a plain string with up to 8 decimals, trailing zeros removed ("0.5", "-1.75", "100").
string Num(const double value)
  {
   string s = DoubleToString(value, 8);
   int len = StringLen(s);
   if(StringFind(s, ".") >= 0)
     {
      while(len > 0 && StringGetCharacter(s, len - 1) == '0')
         len--;
      if(len > 0 && StringGetCharacter(s, len - 1) == '.')
         len--;
      s = StringSubstr(s, 0, len);
     }
   if(s == "" || s == "-0")
      s = "0";
   return s;
  }

// JSON string with the decimal, or null for 0 (MT5 reports "no SL/TP" as 0).
string OptNum(const double value)
  {
   if(value == 0.0)
      return "null";
   return "\"" + Num(value) + "\"";
  }

//+------------------------------------------------------------------+
//| Broker server time -> UTC                                        |
//| MT5 deal times are broker SERVER time. Like the mt5 service      |
//| (services/mt5 domain/time.py), the offset is                      |
//| TimeTradeServer() - TimeGMT() rounded to the nearest 30 minutes  |
//| and must be a plausible broker offset (-12h..+14h). One offset   |
//| (the current one) is applied to every deal; historical deals on  |
//| the other side of a DST change are shifted by one hour. Set      |
//| AutoServerOffset = false and ServerUtcOffsetMinutes to force it. |
//+------------------------------------------------------------------+
bool ServerOffsetSeconds(int &offset)
  {
   if(!AutoServerOffset)
     {
      offset = ServerUtcOffsetMinutes * 60;
      return true;
     }
   long diff = (long)TimeTradeServer() - (long)TimeGMT();
   long rounded = (long)MathRound((double)diff / OFFSET_STEP_SECONDS) * OFFSET_STEP_SECONDS;
   long residual = diff - rounded;
   if(residual < 0)
      residual = -residual;
   if(rounded < -12 * 3600 || rounded > 14 * 3600 || residual > 600)
     {
      Print("TradingJournalBridge: cannot determine the broker server UTC offset (", diff,
            " s); deals are not queued until it is known. Set AutoServerOffset=false to force it.");
      return false;
     }
   offset = (int)rounded;
   return true;
  }

string UtcIso(const datetime server_time, const int offset_seconds)
  {
   MqlDateTime st;
   TimeToStruct((datetime)((long)server_time - offset_seconds), st);
   return StringFormat("%04d-%02d-%02dT%02d:%02d:%02dZ", st.year, st.mon, st.day, st.hour, st.min, st.sec);
  }

datetime ParseUtcIsoToServer(const string iso, const int offset_seconds)
  {
   if(StringLen(iso) < 19)
      return 0;
   MqlDateTime st;
   ZeroMemory(st);
   st.year = (int)StringToInteger(StringSubstr(iso, 0, 4));
   st.mon  = (int)StringToInteger(StringSubstr(iso, 5, 2));
   st.day  = (int)StringToInteger(StringSubstr(iso, 8, 2));
   st.hour = (int)StringToInteger(StringSubstr(iso, 11, 2));
   st.min  = (int)StringToInteger(StringSubstr(iso, 14, 2));
   st.sec  = (int)StringToInteger(StringSubstr(iso, 17, 2));
   if(st.year < 1970 || st.mon < 1 || st.mon > 12 || st.day < 1 || st.day > 31)
      return 0;
   datetime utc_dt = StructToTime(st);
   if(utc_dt <= 0)
      return 0;
   return (datetime)((long)utc_dt + offset_seconds);
  }

//+------------------------------------------------------------------+
//| HTTP                                                             |
//+------------------------------------------------------------------+
string ErrorCodeOf(const string reply)
  {
   string key = "\"code\":\"";
   int start = StringFind(reply, key);
   if(start < 0)
      return "";
   start += StringLen(key);
   int end = StringFind(reply, "\"", start);
   if(end < 0)
      return "";
   return StringSubstr(reply, start, end - start);
  }

// Returns the HTTP status, or -1 when the request did not reach the server.
int Post(const string path, const string body, string &reply, const string method = "POST")
  {
   char data[];
   char result[];
   string result_headers = "";
   reply = "";
   ArrayResize(data, 0);
   if(StringLen(body) > 0)
     {
      int size = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8);
      if(size > 0 && data[size - 1] == 0)
         ArrayResize(data, size - 1);   // drop the terminating zero: it is not part of the JSON
     }
   ResetLastError();
   int status = WebRequest(method, g_base_url + path, g_headers, HTTP_TIMEOUT_MS, data, result, result_headers);
   int received = ArraySize(result);
   if(received > 0)
      reply = CharArrayToString(result, 0, received > 2048 ? 2048 : received, CP_UTF8);
   if(status == -1)
     {
      int error = GetLastError();
      // 4014 (function not allowed) is what MT5 documents for a URL missing from the
      // WebRequest list; 4060 is the code commonly reported for the same case. Both handled.
      if(error == 4014 || error == 4060)
        {
         string message = "TradingJournalBridge: WebRequest is not allowed for " + g_base_url +
                          ". Add it in Tools > Options > Expert Advisors > Allow WebRequest for listed URL.";
         if(!g_url_alerted)
           {
            Alert(message);
            Comment(message);
            g_url_alerted = true;
           }
         Print(message, " (error ", error, ")");
        }
      else
         Print("TradingJournalBridge: request to ", path, " failed (network error ", error, "); will retry.");
     }
   else if(status >= 300 && status < 400)
      Print("TradingJournalBridge: HTTP ", status, " redirect from ", path,
            ". Set ApiUrl to the final https origin (WebRequest does not follow it); will retry.");
   return status;
  }

SendOutcome Classify(const int status)
  {
   if(status >= 200 && status < 300)
      return SEND_OK;
   if(status == 401)
      return SEND_UNAUTHORIZED;
   if(status == -1 || status == 408 || status == 429 || status >= 500)
      return SEND_RETRY;
   if(status >= 400)
      return SEND_DROP;
   return SEND_RETRY;   // unexpected 1xx/3xx: keep the data
  }

void StopUnauthorized()
  {
   if(g_stopped)
      return;
   g_stopped = true;
   string message = "TradingJournalBridge: the ingest token was rejected (unknown or revoked). " +
                    "Sending stopped. Create a new token in the web app and set it in the EA inputs.";
   Alert(message);
   Comment(message);
   Print(message);
  }

void ScheduleRetry(const int status)
  {
   g_failures++;
   int delay = BACKOFF_BASE_SECONDS;
   for(int i = 1; i < g_failures && delay < BACKOFF_CAP_SECONDS; i++)
      delay *= 2;
   if(delay > BACKOFF_CAP_SECONDS)
      delay = BACKOFF_CAP_SECONDS;
   g_next_retry = TimeLocal() + delay;
   Print("TradingJournalBridge: deals kept in the queue (HTTP ", status, "); retry in ", delay, " s.");
  }

//+------------------------------------------------------------------+
//| File queue: one deal JSON object per line                        |
//| <terminal data folder>\MQL5\Files\TradingJournalBridge\          |
//|   queue_<login>_<server>.jsonl                                   |
//+------------------------------------------------------------------+
// True when the line is exactly one JSON object: it starts with '{', and the brace depth
// (braces inside JSON strings ignored) stays > 0 until the last character, where it is 0.
// Rejects a torn line joined to the next one, e.g. {"ticket":1,"sym{"ticket":2,...}.
bool IsSingleJsonObject(const string line)
  {
   int len = StringLen(line);
   if(len < 2 || StringGetCharacter(line, 0) != '{')
      return false;
   int depth = 0;
   bool in_string = false;
   bool escaped = false;
   for(int i = 0; i < len; i++)
     {
      ushort c = StringGetCharacter(line, i);
      if(in_string)
        {
         if(escaped)
            escaped = false;
         else if(c == 92)
            escaped = true;
         else if(c == 34)
            in_string = false;
         continue;
        }
      if(c == 34)
         in_string = true;
      else if(c == '{')
         depth++;
      else if(c == '}')
        {
         depth--;
         if(depth < 0 || (depth == 0 && i != len - 1))
            return false;
        }
     }
   return depth == 0 && !in_string;
  }

// Defensive: tolerates a BOM, \r\r\n line ends and empty lines; drops torn or joined lines.
string CleanLine(const string raw)
  {
   string line = TrimText(raw);
   int len = StringLen(line);
   if(len == 0)
      return "";
   if(!IsSingleJsonObject(line))
     {
      Print("TradingJournalBridge: skipping a corrupt queue line (", len, " chars).");
      return "";
     }
   return line;
  }

bool AppendToQueue(const string &lines[], const int count)
  {
   int handle = FileOpen(g_queue_file, FILE_READ | FILE_WRITE | FILE_TXT | FILE_UNICODE);
   if(handle == INVALID_HANDLE)
     {
      Print("TradingJournalBridge: cannot open the queue file ", g_queue_file, " (error ", GetLastError(), ").");
      return false;
     }
   FileSeek(handle, 0, SEEK_END);
   // Start on a fresh line: if a crash tore the last line (no line end), the new deals must
   // not be joined onto it. Written unconditionally instead of peeking at the last character
   // (no text/binary mode mixing); the empty line is skipped on read and removed on rewrite.
   bool ok = FileWriteString(handle, "\r\n") > 0;
   for(int i = 0; i < count && ok; i++)
      if(FileWriteString(handle, lines[i] + "\r\n") == 0)
         ok = false;
   int write_error = ok ? 0 : GetLastError();   // read before FileFlush/FileClose can reset it
   FileFlush(handle);
   FileClose(handle);
   if(!ok)
     {
      // Lines written before the failure stay (resending is harmless); the caller does not
      // advance the high-water mark, so the next scan queues every one of these deals again.
      Print("TradingJournalBridge: cannot write to the queue file ", g_queue_file, " (error ", write_error, ").");
      return false;
     }
   return true;
  }

int ReadQueue(string &lines[])
  {
   ArrayResize(lines, 0);
   if(!FileIsExist(g_queue_file))
      return 0;
   int handle = FileOpen(g_queue_file, FILE_READ | FILE_TXT | FILE_UNICODE);
   if(handle == INVALID_HANDLE)
     {
      Print("TradingJournalBridge: cannot read the queue file ", g_queue_file, " (error ", GetLastError(), ").");
      return 0;
     }
   int count = 0;
   while(!FileIsEnding(handle))
     {
      string line = CleanLine(FileReadString(handle));
      if(line == "")
         continue;
      ArrayResize(lines, count + 1, 1024);
      lines[count] = line;
      count++;
     }
   FileClose(handle);
   return count;
  }

// Keeps lines[from..total-1]; written to a temp file first so a crash never truncates the queue.
void RewriteQueue(const string &lines[], const int from, const int total)
  {
   if(from >= total)
     {
      FileDelete(g_queue_file);
      return;
     }
   string temp = g_queue_file + ".tmp";
   int handle = FileOpen(temp, FILE_WRITE | FILE_TXT | FILE_UNICODE);
   if(handle == INVALID_HANDLE)
     {
      Print("TradingJournalBridge: cannot rewrite the queue (error ", GetLastError(), "); sent deals may be resent.");
      return;
     }
   bool ok = true;
   for(int i = from; i < total && ok; i++)
      if(FileWriteString(handle, lines[i] + "\r\n") == 0)
         ok = false;
   int write_error = ok ? 0 : GetLastError();   // read before FileClose can reset it
   if(ok)
      FileFlush(handle);
   FileClose(handle);
   if(!ok)
     {
      // Never replace the real queue with a partial copy: keep it (sent deals are resent later).
      Print("TradingJournalBridge: cannot write the new queue (error ", write_error, "); the old queue is kept.");
      FileDelete(temp);
      return;
     }
   if(!FileMove(temp, 0, g_queue_file, FILE_REWRITE))
      Print("TradingJournalBridge: cannot replace the queue file (error ", GetLastError(), ").");
  }

string BatchJson(const string &lines[], const int start, const int count)
  {
   string body = "{\"account_login\":" + IntegerToString(g_login) +
                 ",\"server\":" + JsonString(g_server) + ",\"deals\":[";
   for(int i = 0; i < count; i++)
     {
      if(i > 0)
         body += ",";
      body += lines[start + i];
     }
   body += "]}";
   return body;
  }

void FlushQueue()
  {
   if(!g_started || g_stopped)
      return;
   if(g_next_retry > 0 && TimeLocal() < g_next_retry)
      return;
   string lines[];
   int total = ReadQueue(lines);
   if(total <= 0)
      return;
   int done = 0;
   int batches = 0;
   while(done < total && batches < MAX_BATCHES_PER_FLUSH)
     {
      int count = total - done;
      if(count > BATCH_SIZE)
         count = BATCH_SIZE;
      string reply = "";
      int status = Post(DEALS_PATH, BatchJson(lines, done, count), reply);
      SendOutcome outcome = Classify(status);
      if(outcome == SEND_OK)
        {
         g_failures = 0;
         g_next_retry = 0;
         done += count;
         batches++;
         continue;
        }
      if(outcome == SEND_DROP)
        {
         Print("TradingJournalBridge: dropped a batch of ", count, " deals that the server can never accept (HTTP ",
               status, " ", ErrorCodeOf(reply), "): ", reply);
         done += count;
         batches++;
         continue;
        }
      if(outcome == SEND_UNAUTHORIZED)
         StopUnauthorized();
      else
         ScheduleRetry(status);
      break;
     }
   if(done > 0)
      RewriteQueue(lines, done, total);
  }

//+------------------------------------------------------------------+
//| Deals: history scan -> queue                                     |
//| A high-water mark (newest queued deal time, broker server time)  |
//| is kept in a terminal global variable so a restart only re-reads |
//| the last STARTUP_RESCAN_SECONDS. Resending is safe: the server   |
//| is idempotent by (user, account, ticket).                        |
//+------------------------------------------------------------------+
bool RecentlyQueued(const ulong ticket)
  {
   for(int i = 0; i < g_recent_count; i++)
      if(g_recent_tickets[i] == ticket)
         return true;
   return false;
  }

void RememberQueued(const ulong ticket, const datetime queued_time)
  {
   ArrayResize(g_recent_tickets, g_recent_count + 1, 256);
   ArrayResize(g_recent_times, g_recent_count + 1, 256);
   g_recent_tickets[g_recent_count] = ticket;
   g_recent_times[g_recent_count] = queued_time;
   g_recent_count++;
  }

void PruneRecent()
  {
   datetime oldest = (datetime)((long)g_hwm_time - SCAN_OVERLAP_SECONDS);
   int kept = 0;
   for(int i = 0; i < g_recent_count; i++)
     {
      if(g_recent_times[i] < oldest)
         continue;
      g_recent_tickets[kept] = g_recent_tickets[i];
      g_recent_times[kept] = g_recent_times[i];
      kept++;
     }
   g_recent_count = kept;
   ArrayResize(g_recent_tickets, kept, 256);
   ArrayResize(g_recent_times, kept, 256);
  }

string DealJson(const ulong ticket, const int offset)
  {
   string symbol = StringSubstr(HistoryDealGetString(ticket, DEAL_SYMBOL), 0, MAX_SYMBOL_CHARS);
   string comment = StringSubstr(HistoryDealGetString(ticket, DEAL_COMMENT), 0, MAX_COMMENT_CHARS);
   datetime deal_time = (datetime)HistoryDealGetInteger(ticket, DEAL_TIME);
   string json = "{\"ticket\":" + IntegerToString((long)ticket);
   json += ",\"position_id\":" + IntegerToString(HistoryDealGetInteger(ticket, DEAL_POSITION_ID));
   json += ",\"time\":\"" + UtcIso(deal_time, offset) + "\"";
   json += ",\"type\":" + IntegerToString(HistoryDealGetInteger(ticket, DEAL_TYPE));
   json += ",\"entry\":" + IntegerToString(HistoryDealGetInteger(ticket, DEAL_ENTRY));
   json += ",\"symbol\":" + JsonString(symbol);
   json += ",\"volume\":\"" + Num(HistoryDealGetDouble(ticket, DEAL_VOLUME)) + "\"";
   json += ",\"price\":\"" + Num(HistoryDealGetDouble(ticket, DEAL_PRICE)) + "\"";
   json += ",\"commission\":\"" + Num(HistoryDealGetDouble(ticket, DEAL_COMMISSION)) + "\"";
   json += ",\"swap\":\"" + Num(HistoryDealGetDouble(ticket, DEAL_SWAP)) + "\"";
   json += ",\"fee\":\"" + Num(HistoryDealGetDouble(ticket, DEAL_FEE)) + "\"";
   json += ",\"profit\":\"" + Num(HistoryDealGetDouble(ticket, DEAL_PROFIT)) + "\"";
   json += ",\"sl\":" + OptNum(HistoryDealGetDouble(ticket, DEAL_SL));
   json += ",\"tp\":" + OptNum(HistoryDealGetDouble(ticket, DEAL_TP));
   json += ",\"comment\":" + JsonString(comment);
   json += "}";
   return json;
  }

// Queues every deal with time >= from that was not queued in this session's overlap window.
void CollectNewDeals(const datetime from)
  {
   if(!g_started || g_stopped)
      return;
   int offset = 0;
   if(!ServerOffsetSeconds(offset))
      return;
   if(!HistorySelect(from, TimeCurrent() + 86400))
     {
      Print("TradingJournalBridge: HistorySelect failed (error ", GetLastError(), ").");
      return;
     }
   int total = HistoryDealsTotal();
   string lines[];
   ulong tickets[];
   datetime times[];
   int count = 0;
   for(int i = 0; i < total; i++)
     {
      ulong ticket = HistoryDealGetTicket(i);
      if(ticket == 0)
         continue;
      datetime deal_time = (datetime)HistoryDealGetInteger(ticket, DEAL_TIME);
      if(deal_time < from || RecentlyQueued(ticket))
         continue;
      long type = HistoryDealGetInteger(ticket, DEAL_TYPE);
      if((type == DEAL_TYPE_BUY || type == DEAL_TYPE_SELL) && HistoryDealGetDouble(ticket, DEAL_VOLUME) <= 0.0)
        {
         // The bridge rejects the whole batch for such a deal; skip it instead.
         Print("TradingJournalBridge: skipping deal ", ticket, " (buy/sell with zero volume).");
         continue;
        }
      ArrayResize(lines, count + 1, 1024);
      ArrayResize(tickets, count + 1, 1024);
      ArrayResize(times, count + 1, 1024);
      lines[count] = DealJson(ticket, offset);
      tickets[count] = ticket;
      times[count] = deal_time;
      count++;
     }
   if(count == 0)
      return;
   if(!AppendToQueue(lines, count))
      return;   // nothing remembered: the next scan queues them again
   for(int i = 0; i < count; i++)
     {
      RememberQueued(tickets[i], times[i]);
      if(times[i] > g_hwm_time)
         g_hwm_time = times[i];
     }
   PruneRecent();
   GlobalVariableSet(g_hwm_name, (double)(long)g_hwm_time);
   GlobalVariablesFlush();
  }

datetime OverlapStart(const long window)
  {
   long start = (long)g_hwm_time - window;
   return start > 0 ? (datetime)start : 0;
  }

//+------------------------------------------------------------------+
//| Account metadata, market data, open positions & command execution|
//+------------------------------------------------------------------+
string TradeModeString()
  {
   long mode = AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(mode == ACCOUNT_TRADE_MODE_DEMO)
      return "demo";
   if(mode == ACCOUNT_TRADE_MODE_CONTEST)
      return "contest";
   return "real";
  }

string MarginModeString()
  {
   long mode = AccountInfoInteger(ACCOUNT_MARGIN_MODE);
   if(mode == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING)
      return "hedging";
   return "netting";
  }

string JsonExtractField(const string json, const string key)
  {
   string pattern = "\"" + key + "\":";
   int pos = StringFind(json, pattern);
   if(pos < 0)
      return "";
   pos += StringLen(pattern);
   int len = StringLen(json);
   while(pos < len && StringGetCharacter(json, pos) <= 32)
      pos++;
   if(pos >= len)
      return "";
   ushort first = StringGetCharacter(json, pos);
   if(first == '"')
     {
      int start = pos + 1;
      int end = start;
      while(end < len && StringGetCharacter(json, end) != '"')
         end++;
      return StringSubstr(json, start, end - start);
     }
   int start = pos;
   int end = start;
   while(end < len)
     {
      ushort c = StringGetCharacter(json, end);
      if(c == ',' || c == '}' || c == ']' || c <= 32)
         break;
      end++;
     }
   string raw = StringSubstr(json, start, end - start);
   return raw == "null" ? "" : raw;
  }

void UpdateAdaptivePollInterval(const string reply)
  {
   string raw = JsonExtractField(reply, "command_poll_interval_seconds");
   if(raw == "")
      raw = JsonExtractField(reply, "poll_interval_seconds");
   int desired = (int)StringToInteger(raw);
   if(desired < ARMED_POLL_SECONDS)
      desired = IDLE_COMMAND_POLL_SECONDS;
   else if(desired > IDLE_COMMAND_POLL_SECONDS)
      desired = IDLE_COMMAND_POLL_SECONDS;
   if(desired != g_poll_seconds)
     {
      g_poll_seconds = desired;
      EventSetTimer(g_poll_seconds);
     }
  }

string TimeframeName(const ENUM_TIMEFRAMES tf)
  {
   if(tf == PERIOD_M1) return "M1";
   if(tf == PERIOD_M5) return "M5";
   if(tf == PERIOD_M15) return "M15";
   if(tf == PERIOD_M30) return "M30";
   if(tf == PERIOD_H1) return "H1";
   if(tf == PERIOD_H4) return "H4";
   if(tf == PERIOD_D1) return "D1";
   if(tf == PERIOD_W1) return "W1";
   if(tf == PERIOD_MN1) return "MN1";
   return "M15";
  }

ENUM_TIMEFRAMES StringToTimeframe(const string tf)
  {
   if(tf == "M1") return PERIOD_M1;
   if(tf == "M5") return PERIOD_M5;
   if(tf == "M15") return PERIOD_M15;
   if(tf == "M30") return PERIOD_M30;
   if(tf == "H1") return PERIOD_H1;
   if(tf == "H4") return PERIOD_H4;
   if(tf == "D1") return PERIOD_D1;
   if(tf == "W1") return PERIOD_W1;
   if(tf == "MN1") return PERIOD_MN1;
   return PERIOD_CURRENT;
  }

ENUM_ORDER_TYPE_FILLING SelectFillingMode(const string symbol)
  {
   long filling = SymbolInfoInteger(symbol, SYMBOL_FILLING_MODE);
   if((filling & SYMBOL_FILLING_FOK) != 0)
      return ORDER_FILLING_FOK;
   if((filling & SYMBOL_FILLING_IOC) != 0)
      return ORDER_FILLING_IOC;
   return ORDER_FILLING_RETURN;
  }

bool IsOrderAlreadyProcessed(const string command_id)
  {
   if(command_id == "")
      return false;
   for(int i = 0; i < 128; i++)
      if(g_processed_cmd_ids[i] == command_id)
         return true;
   string marker = "TB:" + command_id;
   int pos_total = PositionsTotal();
   for(int i = 0; i < pos_total; i++)
     {
      ulong pticket = PositionGetTicket(i);
      if(pticket > 0 && PositionGetString(POSITION_COMMENT) == marker)
         return true;
     }
   if(HistorySelect(TimeCurrent() - 86400, TimeCurrent() + 3600))
     {
      int dtotal = HistoryDealsTotal();
      for(int i = 0; i < dtotal; i++)
        {
         ulong dticket = HistoryDealGetTicket(i);
         if(dticket > 0 && HistoryDealGetString(dticket, DEAL_COMMENT) == marker)
            return true;
        }
     }
   return false;
  }

void RememberProcessedCommand(const string command_id)
  {
   if(command_id == "")
      return;
   g_processed_cmd_ids[g_processed_cmd_idx] = command_id;
   g_processed_cmd_idx = (g_processed_cmd_idx + 1) % 128;
  }

int ResolveStreamSymbols(string &symbols[])
  {
   ArrayResize(symbols, 0);
   int count = 0;
   if(TrimText(StreamSymbols) == "")
     {
      ArrayResize(symbols, 1);
      symbols[0] = _Symbol;
      return 1;
     }
   string parts[];
   int n = StringSplit(StreamSymbols, ',', parts);
   for(int i = 0; i < n; i++)
     {
      string s = TrimText(parts[i]);
      if(s != "")
        {
         ArrayResize(symbols, count + 1);
         symbols[count++] = s;
        }
     }
   return count;
  }

string CandleJson(const string sym, const string tf_str, const MqlRates &rate, const int offset)
  {
   return "{\"symbol\":" + JsonString(sym) +
          ",\"timeframe\":" + JsonString(tf_str) +
          ",\"time\":\"" + UtcIso(rate.time, offset) + "\"" +
          ",\"open\":\"" + Num(rate.open) + "\"" +
          ",\"high\":\"" + Num(rate.high) + "\"" +
          ",\"low\":\"" + Num(rate.low) + "\"" +
          ",\"close\":\"" + Num(rate.close) + "\"" +
          ",\"tick_volume\":" + IntegerToString((long)rate.tick_volume) +
          ",\"spread_points\":" + IntegerToString(rate.spread) + "}";
  }

void BackfillMarketCandles()
  {
   if(!g_started || g_stopped || !g_heartbeat_ok || g_candles_backfilled)
      return;
   int bars_to_fetch = BackfillBars;
   if(bars_to_fetch <= 0)
     {
      g_candles_backfilled = true;
      return;
     }
   if(bars_to_fetch > MAX_BACKFILL_BARS)
      bars_to_fetch = MAX_BACKFILL_BARS;
   int offset = 0;
   if(!ServerOffsetSeconds(offset))
      return;
   string symbols[];
   int count = ResolveStreamSymbols(symbols);
   if(count == 0)
     {
      g_candles_backfilled = true;
      return;
     }

   string tf_str = TimeframeName(StreamTimeframe);
   bool all_ok = true;
   for(int i = 0; i < count; i++)
     {
      string sym = symbols[i];
      SymbolSelect(sym, true);
      MqlRates rates[];
      ArraySetAsSeries(rates, false);
      int copied = CopyRates(sym, StreamTimeframe, 1, bars_to_fetch, rates);
      if(copied <= 0)
        {
         Print("TradingJournalBridge: CopyRates returned ", copied, " bars for ", sym, " ", tf_str,
               " (error ", GetLastError(), ").");
         continue;
        }
      int sent_idx = 0;
      while(sent_idx < copied)
        {
         int batch_end = sent_idx + CANDLE_BATCH_SIZE;
         if(batch_end > copied)
            batch_end = copied;
         string candles_json = "";
         for(int b = sent_idx; b < batch_end; b++)
           {
            if(candles_json != "")
               candles_json += ",";
            candles_json += CandleJson(sym, tf_str, rates[b], offset);
           }
         string body = "{\"account_login\":" + IntegerToString(g_login) +
                       ",\"server\":" + JsonString(g_server) +
                       ",\"candles\":[" + candles_json + "]" +
                       ",\"quotes\":[]}";
         string reply = "";
         int status = Post(MARKET_PATH, body, reply);
         SendOutcome outcome = Classify(status);
         if(outcome == SEND_UNAUTHORIZED)
           {
            StopUnauthorized();
            return;
           }
         if(outcome == SEND_RETRY)
           {
            all_ok = false;
            Print("TradingJournalBridge: market backfill batch paused on ", sym, " (HTTP ", status, "); will retry.");
            return;
           }
         if(outcome == SEND_DROP)
            Print("TradingJournalBridge: market backfill batch dropped for ", sym, " (HTTP ", status, " ", ErrorCodeOf(reply), ").");
         sent_idx = batch_end;
        }
     }
   if(all_ok)
     {
      g_candles_backfilled = true;
      Print("TradingJournalBridge: historical candle backfill complete (", count, " symbol(s), up to ", bars_to_fetch, " ", tf_str, " bars).");
     }
  }

void PushMarketSnapshot()
  {
   if(!g_started || g_stopped || !g_heartbeat_ok)
      return;
   int offset = 0;
   if(!ServerOffsetSeconds(offset))
      return;
   string symbols[];
   int count = ResolveStreamSymbols(symbols);
   if(count == 0)
      return;

   string tf_str = TimeframeName(StreamTimeframe);
   string candles_json = "";
   string quotes_json = "";
   string tfs_raw = TrimText(StreamTimeframes);
   for(int i = 0; i < count; i++)
     {
      string sym = symbols[i];
      if(tfs_raw == "")
        {
         MqlRates rates[];
         if(CopyRates(sym, StreamTimeframe, 1, 2, rates) > 0)
           {
            for(int b = 0; b < ArraySize(rates); b++)
              {
               if(candles_json != "")
                  candles_json += ",";
               candles_json += CandleJson(sym, tf_str, rates[b], offset);
              }
           }
        }
      else
        {
         string tf_parts[];
         int tf_n = StringSplit(tfs_raw, ',', tf_parts);
         for(int t = 0; t < tf_n; t++)
           {
            string tfs = TrimText(tf_parts[t]);
            ENUM_TIMEFRAMES tf_enum = StringToTimeframe(tfs);
            if(tf_enum == PERIOD_CURRENT)
               continue;
            MqlRates rates[];
            if(CopyRates(sym, tf_enum, 1, 2, rates) > 0)
              {
               for(int b = 0; b < ArraySize(rates); b++)
                 {
                  if(candles_json != "")
                     candles_json += ",";
                  candles_json += CandleJson(sym, tfs, rates[b], offset);
                 }
              }
           }
        }
      MqlTick tick;
      if(SymbolInfoTick(sym, tick) && tick.bid > 0 && tick.ask > 0)
        {
         if(quotes_json != "")
            quotes_json += ",";
         double pt = SymbolInfoDouble(sym, SYMBOL_POINT);
         double tick_sz = SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_SIZE);
         if(tick_sz <= 0)
            tick_sz = pt;
         double tick_val = SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_VALUE);
         long stops_lvl = SymbolInfoInteger(sym, SYMBOL_TRADE_STOPS_LEVEL);
         long freeze_lvl = SymbolInfoInteger(sym, SYMBOL_TRADE_FREEZE_LEVEL);
         bool mkt_open = (SymbolInfoInteger(sym, SYMBOL_TRADE_MODE) != SYMBOL_TRADE_MODE_DISABLED);
         int spread_pts = pt > 0 ? (int)MathRound((tick.ask - tick.bid) / pt) : (int)SymbolInfoInteger(sym, SYMBOL_SPREAD);
         quotes_json += "{\"symbol\":" + JsonString(sym) +
                        ",\"bid\":\"" + Num(tick.bid) + "\"" +
                        ",\"ask\":\"" + Num(tick.ask) + "\"" +
                        ",\"spread_points\":" + IntegerToString(spread_pts) +
                        ",\"point\":\"" + Num(pt) + "\"" +
                        ",\"contract_size\":\"" + Num(SymbolInfoDouble(sym, SYMBOL_TRADE_CONTRACT_SIZE)) + "\"" +
                        ",\"tick_size\":\"" + Num(tick_sz) + "\"" +
                        ",\"tick_value\":\"" + Num(tick_val) + "\"" +
                        ",\"volume_min\":\"" + Num(SymbolInfoDouble(sym, SYMBOL_VOLUME_MIN)) + "\"" +
                        ",\"volume_step\":\"" + Num(SymbolInfoDouble(sym, SYMBOL_VOLUME_STEP)) + "\"" +
                        ",\"volume_max\":\"" + Num(SymbolInfoDouble(sym, SYMBOL_VOLUME_MAX)) + "\"" +
                        ",\"stops_level\":" + IntegerToString(stops_lvl) +
                        ",\"freeze_level\":" + IntegerToString(freeze_lvl) +
                        ",\"market_open\":" + (mkt_open ? "true" : "false") +
                        ",\"tick_time\":\"" + UtcIso(tick.time, offset) + "\"}";
        }
     }
   if(candles_json == "" && quotes_json == "")
      return;
   string body = "{\"account_login\":" + IntegerToString(g_login) +
                 ",\"server\":" + JsonString(g_server) +
                 ",\"candles\":[" + candles_json + "]" +
                 ",\"quotes\":[" + quotes_json + "]}";
   string reply = "";
   int status = Post(MARKET_PATH, body, reply);
   if(Classify(status) == SEND_UNAUTHORIZED)
      StopUnauthorized();
  }

void PushOpenPositions()
  {
   if(!g_started || g_stopped || !g_heartbeat_ok)
      return;
   int offset = 0;
   if(!ServerOffsetSeconds(offset))
      return;
   string items = "";
   int total = PositionsTotal();
   for(int i = 0; i < total; i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      string side = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? "BUY" : "SELL";
      datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
      if(items != "")
         items += ",";
      items += "{\"ticket\":" + IntegerToString((long)ticket) +
               ",\"symbol\":" + JsonString(PositionGetString(POSITION_SYMBOL)) +
               ",\"side\":" + JsonString(side) +
               ",\"volume_lots\":\"" + Num(PositionGetDouble(POSITION_VOLUME)) + "\"" +
               ",\"open_price\":\"" + Num(PositionGetDouble(POSITION_PRICE_OPEN)) + "\"" +
               ",\"sl\":" + OptNum(PositionGetDouble(POSITION_SL)) +
               ",\"tp\":" + OptNum(PositionGetDouble(POSITION_TP)) +
               ",\"profit\":\"" + Num(PositionGetDouble(POSITION_PROFIT)) + "\"" +
               ",\"magic\":" + IntegerToString(PositionGetInteger(POSITION_MAGIC)) +
               ",\"comment\":" + JsonString(PositionGetString(POSITION_COMMENT)) +
               ",\"opened_at\":\"" + UtcIso(opened, offset) + "\"}";
     }
   string body = "{\"account_login\":" + IntegerToString(g_login) +
                 ",\"server\":" + JsonString(g_server) +
                 ",\"positions\":[" + items + "]}";
   string reply = "";
   int status = Post(POSITIONS_PATH, body, reply);
   if(Classify(status) == SEND_UNAUTHORIZED)
      StopUnauthorized();
  }

void SendCommandAck(const string cmd_id,
                    const string outcome,
                    const uint retcode,
                    const string message,
                    const ulong deal_ticket,
                    const ulong pos_ticket,
                    const double fill_price)
  {
   string path = COMMANDS_ACK_PREFIX + cmd_id + "/ack";
   string body = "{\"outcome\":" + JsonString(outcome) +
                 ",\"retcode\":" + IntegerToString((long)retcode) +
                 ",\"message\":" + JsonString(message) +
                 ",\"deal_ticket\":" + IntegerToString((long)deal_ticket) +
                 ",\"position_ticket\":" + IntegerToString((long)pos_ticket) +
                 ",\"fill_price\":" + OptNum(fill_price) + "}";
   string reply = "";
   Post(path, body, reply);
  }

void ExecuteFetchCandlesCommand(const string cmd_id, const string sym, const string reply)
  {
   string tf_str = JsonExtractField(reply, "timeframe");
   string start_iso = JsonExtractField(reply, "start_time");
   string end_iso = JsonExtractField(reply, "end_time");
   ENUM_TIMEFRAMES tf = StringToTimeframe(tf_str);
   if(sym == "" || tf == PERIOD_CURRENT)
     {
      SendCommandAck(cmd_id, "rejected", 0, "Invalid symbol or timeframe", 0, 0, 0.0);
      return;
     }
   int offset = 0;
   if(!ServerOffsetSeconds(offset))
     {
      SendCommandAck(cmd_id, "rejected", 0, "Cannot determine server UTC offset", 0, 0, 0.0);
      return;
     }
   datetime start_server = ParseUtcIsoToServer(start_iso, offset);
   datetime end_server = ParseUtcIsoToServer(end_iso, offset);
   if(start_server <= 0 || end_server <= 0 || start_server >= end_server)
     {
      SendCommandAck(cmd_id, "rejected", 0, "Invalid start_time or end_time", 0, 0, 0.0);
      return;
     }

   SymbolSelect(sym, true);
   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   int copied = 0;
   for(int attempt = 0; attempt < 4; attempt++)
     {
      copied = CopyRates(sym, tf, start_server, end_server, rates);
      if(copied > 0)
         break;
      if(attempt < 3)
         Sleep(500);
     }
   if(copied < 0)
     {
      SendCommandAck(cmd_id, "rejected", (uint)GetLastError(),
                     "CopyRates failed for " + sym + " " + tf_str, 0, 0, 0.0);
      return;
     }
   if(copied == 0)
     {
      SendCommandAck(cmd_id, "done", 0, "Uploaded 0 candles", 0, 0, 0.0);
      return;
     }

   datetime current_open_bar_time = iTime(sym, tf, 0);
   int sent_count = 0;
   int batch_count = 0;
   string candles_json = "";
   for(int b = 0; b < copied; b++)
     {
      if(current_open_bar_time > 0 && rates[b].time >= current_open_bar_time)
         continue;
      if(candles_json != "")
         candles_json += ",";
      candles_json += CandleJson(sym, tf_str, rates[b], offset);
      batch_count++;
      if(batch_count >= CANDLE_BATCH_SIZE)
        {
         string body = "{\"account_login\":" + IntegerToString(g_login) +
                       ",\"server\":" + JsonString(g_server) +
                       ",\"candles\":[" + candles_json + "]" +
                       ",\"quotes\":[]}";
         string post_reply = "";
         int status = Post(MARKET_PATH, body, post_reply);
         SendOutcome outcome = Classify(status);
         if(outcome == SEND_UNAUTHORIZED)
           {
            StopUnauthorized();
            return;
           }
         if(outcome != SEND_OK)
           {
            SendCommandAck(cmd_id, "rejected", (uint)status,
                           "Candle upload failed (HTTP " + IntegerToString(status) + ")", 0, 0, 0.0);
            return;
           }
         sent_count += batch_count;
         candles_json = "";
         batch_count = 0;
        }
     }
   if(batch_count > 0)
     {
      string body = "{\"account_login\":" + IntegerToString(g_login) +
                    ",\"server\":" + JsonString(g_server) +
                    ",\"candles\":[" + candles_json + "]" +
                    ",\"quotes\":[]}";
      string post_reply = "";
      int status = Post(MARKET_PATH, body, post_reply);
      SendOutcome outcome = Classify(status);
      if(outcome == SEND_UNAUTHORIZED)
        {
         StopUnauthorized();
         return;
        }
      if(outcome != SEND_OK)
        {
         SendCommandAck(cmd_id, "rejected", (uint)status,
                        "Candle upload failed (HTTP " + IntegerToString(status) + ")", 0, 0, 0.0);
         return;
        }
      sent_count += batch_count;
     }
   SendCommandAck(cmd_id, "done", 0, "Uploaded " + IntegerToString(sent_count) + " candles", 0, 0, 0.0);
  }

void PollAndExecuteCommand()
  {
   if(!g_started || g_stopped || !g_heartbeat_ok)
      return;
   string query = COMMANDS_NEXT_PATH + "?account_login=" + IntegerToString(g_login) + "&server=" + UrlEncode(g_server);
   string reply = "";
   int status = Post(query, "", reply, "GET");
   if(Classify(status) == SEND_UNAUTHORIZED)
     {
      StopUnauthorized();
      return;
     }
   if(status < 200 || status >= 300)
      return;
   UpdateAdaptivePollInterval(reply);

   string cmd_id = JsonExtractField(reply, "id");
   string idemp_id = JsonExtractField(reply, "command_id");
   string action = JsonExtractField(reply, "action");
   if(cmd_id == "" || action == "")
      return;

   string sym = JsonExtractField(reply, "symbol");
   if(action == "FETCH_CANDLES")
     {
      ExecuteFetchCandlesCommand(cmd_id, sym, reply);
      return;
     }

   long trade_mode = AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(trade_mode == ACCOUNT_TRADE_MODE_REAL)
     {
      if(!EnableOrderExecution || !AllowRealAccountExecution)
        {
         string deny_msg = EnableOrderExecution
            ? "Real account execution locked (AllowRealAccountExecution=false)"
            : "Order execution disabled in EA";
         SendCommandAck(cmd_id, "rejected", 0, deny_msg, 0, 0, 0.0);
         return;
        }
     }
   else if(trade_mode == ACCOUNT_TRADE_MODE_DEMO)
     {
      if(!EnableOrderExecution && !AllowDemoExecution)
        {
         SendCommandAck(cmd_id, "rejected", 0, "Order execution disabled in EA", 0, 0, 0.0);
         return;
        }
     }
   else if(!EnableOrderExecution)
     {
      SendCommandAck(cmd_id, "rejected", 0, "Order execution disabled in EA", 0, 0, 0.0);
      return;
     }

   if(action == "OPEN_MARKET" && IsOrderAlreadyProcessed(idemp_id))
     {
      SendCommandAck(cmd_id, "done", TRADE_RETCODE_DONE, "Already processed by EA guard", 0, 0, 0.0);
      return;
     }

   string side = JsonExtractField(reply, "side");
   double vol = StringToDouble(JsonExtractField(reply, "volume_lots"));
   double sl = StringToDouble(JsonExtractField(reply, "sl"));
   double tp = StringToDouble(JsonExtractField(reply, "tp"));
   ulong pos_ticket = (ulong)StringToInteger(JsonExtractField(reply, "position_ticket"));
   long magic = StringToInteger(JsonExtractField(reply, "magic"));
   string comment = "TB:" + idemp_id;

   MqlTradeRequest request;
   MqlTradeResult res;
   ZeroMemory(request);
   ZeroMemory(res);

   if(action == "CLOSE_POSITION")
     {
      if(!PositionSelectByTicket(pos_ticket))
        {
         SendCommandAck(cmd_id, "rejected", TRADE_RETCODE_POSITION_CLOSED, "Position not found", 0, pos_ticket, 0.0);
         return;
        }
      string psym = PositionGetString(POSITION_SYMBOL);
      long ptype = PositionGetInteger(POSITION_TYPE);
      double pvol = PositionGetDouble(POSITION_VOLUME);
      request.action = TRADE_ACTION_DEAL;
      request.position = pos_ticket;
      request.symbol = psym;
      request.volume = pvol;
      request.type = (ptype == POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      request.price = SymbolInfoDouble(psym, request.type == ORDER_TYPE_BUY ? SYMBOL_ASK : SYMBOL_BID);
      request.deviation = 20;
      request.magic = (ulong)magic;
      request.comment = comment;
      request.type_filling = SelectFillingMode(psym);
     }
   else if(action == "MODIFY_SL_TP")
     {
      if(!PositionSelectByTicket(pos_ticket))
        {
         SendCommandAck(cmd_id, "rejected", TRADE_RETCODE_POSITION_CLOSED, "Position not found", 0, pos_ticket, 0.0);
         return;
        }
      request.action = TRADE_ACTION_SLTP;
      request.position = pos_ticket;
      request.symbol = PositionGetString(POSITION_SYMBOL);
      request.sl = sl;
      request.tp = tp;
     }
   else if(action == "FLATTEN_ALL")
     {
      int closed = 0;
      uint last_rc = TRADE_RETCODE_DONE;
      for(int i = PositionsTotal() - 1; i >= 0; i--)
        {
         ulong pt = PositionGetTicket(i);
         if(pt == 0 || !PositionSelectByTicket(pt))
            continue;
         string fsym = PositionGetString(POSITION_SYMBOL);
         if(sym != "" && sym != "*" && fsym != sym)
            continue;
         long pmagic = PositionGetInteger(POSITION_MAGIC);
         if(magic > 0 && pmagic != magic)
            continue;
         MqlTradeRequest freq;
         MqlTradeResult fres;
         ZeroMemory(freq);
         ZeroMemory(fres);
         freq.action = TRADE_ACTION_DEAL;
         freq.position = pt;
         freq.symbol = fsym;
         freq.volume = PositionGetDouble(POSITION_VOLUME);
         freq.type = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
         freq.price = SymbolInfoDouble(fsym, freq.type == ORDER_TYPE_BUY ? SYMBOL_ASK : SYMBOL_BID);
         freq.deviation = 30;
         freq.type_filling = SelectFillingMode(fsym);
         if(!OrderSend(freq, fres))
            last_rc = fres.retcode;
         else
            closed++;
        }
      SendCommandAck(cmd_id, "done", last_rc, "Flattened " + IntegerToString(closed), 0, 0, 0.0);
      return;
     }
   else if(action == "OPEN_MARKET")
     {
      SymbolSelect(sym, true);
      int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
      request.action = TRADE_ACTION_DEAL;
      request.symbol = sym;
      request.volume = vol;
      request.type = (side == "SELL") ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      request.price = SymbolInfoDouble(sym, request.type == ORDER_TYPE_BUY ? SYMBOL_ASK : SYMBOL_BID);
      request.sl = sl > 0 ? NormalizeDouble(sl, digits) : 0.0;
      request.tp = tp > 0 ? NormalizeDouble(tp, digits) : 0.0;
      request.deviation = 20;
      request.magic = (ulong)magic;
      request.comment = comment;
      request.type_filling = SelectFillingMode(sym);
     }
   else
     {
      SendCommandAck(cmd_id, "rejected", 0, "Unsupported command action: " + action, 0, 0, 0.0);
      return;
     }

   bool sent = OrderSend(request, res);
   uint rc = res.retcode;
   if(sent && (rc == TRADE_RETCODE_DONE || rc == TRADE_RETCODE_PLACED || rc == TRADE_RETCODE_DONE_PARTIAL))
     {
      RememberProcessedCommand(idemp_id);
      SendCommandAck(cmd_id, "done", rc, "Order executed", res.deal, res.order > 0 ? res.order : pos_ticket, res.price);
     }
   else if(rc == TRADE_RETCODE_TIMEOUT || rc == TRADE_RETCODE_CONNECTION)
     {
      SendCommandAck(cmd_id, "ambiguous", rc, res.comment, res.deal, pos_ticket, res.price);
     }
   else
     {
      SendCommandAck(cmd_id, "rejected", rc, res.comment, res.deal, pos_ticket, res.price);
     }
  }

//+------------------------------------------------------------------+
//| Heartbeat                                                        |
//+------------------------------------------------------------------+
void SendHeartbeat()
  {
   if(!g_started || g_stopped)
      return;
   string tz_json = TrimText(BrokerTimezone) == "" ? "null" : JsonString(TrimText(BrokerTimezone));
   long trade_mode = AccountInfoInteger(ACCOUNT_TRADE_MODE);
   bool exec_enabled = (trade_mode == ACCOUNT_TRADE_MODE_DEMO)
      ? (EnableOrderExecution || AllowDemoExecution)
      : (EnableOrderExecution && (trade_mode != ACCOUNT_TRADE_MODE_REAL || AllowRealAccountExecution));
   string body = "{\"account_login\":" + IntegerToString(g_login) +
                 ",\"server\":" + JsonString(g_server) +
                 ",\"balance\":\"" + Num(AccountInfoDouble(ACCOUNT_BALANCE)) + "\"" +
                 ",\"equity\":\"" + Num(AccountInfoDouble(ACCOUNT_EQUITY)) + "\"" +
                 ",\"terminal_build\":" + IntegerToString(TerminalInfoInteger(TERMINAL_BUILD)) +
                 ",\"trade_mode\":" + JsonString(TradeModeString()) +
                 ",\"margin_mode\":" + JsonString(MarginModeString()) +
                 ",\"broker_timezone\":" + tz_json +
                 ",\"order_execution_enabled\":" + (exec_enabled ? "true" : "false") +
                 ",\"allow_real_execution\":" + (AllowRealAccountExecution ? "true" : "false") + "}";
   string reply = "";
   int status = Post(HEARTBEAT_PATH, body, reply);
   SendOutcome outcome = Classify(status);
   if(outcome == SEND_OK)
     {
      g_heartbeat_ok = true;
      g_last_heartbeat_local = TimeLocal();
      UpdateAdaptivePollInterval(reply);
      Comment("TradingJournalBridge: connected (", g_login, " @ ", g_server, ", ", TradeModeString(),
              "/", MarginModeString(), "), poll ", g_poll_seconds, "s");
     }
   else if(outcome == SEND_UNAUTHORIZED)
      StopUnauthorized();
   else
     {
      g_last_heartbeat_local = TimeLocal();
      if(status != -1)
         Print("TradingJournalBridge: heartbeat answered HTTP ", status, " ", ErrorCodeOf(reply));
     }
  }

//+------------------------------------------------------------------+
//| Startup                                                          |
//+------------------------------------------------------------------+
void ResetState()
  {
   g_base_url = "";
   g_headers = "";
   g_login = 0;
   g_server = "";
   g_queue_file = "";
   g_hwm_name = "";
   g_started = false;
   g_stopped = false;
   g_heartbeat_ok = false;
   g_candles_backfilled = false;
   g_url_alerted = false;
   g_failures = 0;
   g_next_retry = 0;
   g_hwm_time = 0;
   g_recent_count = 0;
   g_poll_seconds = IDLE_COMMAND_POLL_SECONDS;
   g_last_heartbeat_local = 0;
   g_last_sync_local = 0;
   g_processed_cmd_idx = 0;
   for(int i = 0; i < 128; i++)
      g_processed_cmd_ids[i] = "";
   ArrayResize(g_recent_tickets, 0);
   ArrayResize(g_recent_times, 0);
  }

bool ValidateInputs()
  {
   string url = TrimText(ApiUrl);
   while(StringLen(url) > 0 && StringGetCharacter(url, StringLen(url) - 1) == '/')
      url = StringSubstr(url, 0, StringLen(url) - 1);
   string lower = url;
   StringToLower(lower);
   int scheme = 0;
   if(StringFind(lower, "https://") == 0)
      scheme = 8;
   else if(StringFind(lower, "http://") == 0)
      scheme = 7;
   if(scheme == 0 || StringLen(url) <= scheme || HasControlOrSpace(url) || StringFind(url, "/", scheme) >= 0)
     {
      Print("TradingJournalBridge: ApiUrl must be an origin like https://api.example.com (no path).");
      return false;
     }
   string token = TrimText(IngestToken);
   if(token == "" || HasControlOrSpace(token))
     {
      Print("TradingJournalBridge: the token input is empty or contains spaces. Paste the token from the web app.");
      return false;
     }
   if(scheme == 7)
     {
      string host = StringSubstr(lower, 7);
      int colon = StringFind(host, ":");
      if(colon >= 0)
         host = StringSubstr(host, 0, colon);
      if(host != "localhost" && host != "127.0.0.1")
         Print("TradingJournalBridge: WARNING ApiUrl uses plain http:// for a remote host, so requests are unencrypted. Use https://.");
     }
   g_base_url = url;
   g_headers = "Content-Type: application/json\r\nAuthorization: Bearer " + token + "\r\n";
   return true;
  }

// Runs once the terminal is connected to an account: heartbeat FIRST (only the heartbeat
// creates the account, deals only touch last_deal_at of an existing one), then backfill.
bool Startup()
  {
   if(g_started)
      return true;
   if(TerminalInfoInteger(TERMINAL_CONNECTED) == 0)
      return false;
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   if(login <= 0 || server == "")
      return false;
   g_login = login;
   g_server = server;
   string key = IntegerToString(login) + "_" + SanitizeName(server, 30);
   FolderCreate(STATE_FOLDER);
   g_queue_file = STATE_FOLDER + "\\queue_" + key + ".jsonl";
   g_hwm_name = "TJB_" + key + "_hwm";
   g_hwm_time = 0;
   if(GlobalVariableCheck(g_hwm_name))
      g_hwm_time = (datetime)(long)GlobalVariableGet(g_hwm_name);
   g_started = true;
   g_heartbeat_ok = false;
   Print("TradingJournalBridge: started for account ", g_login, " @ ", g_server, ", queue file MQL5\\Files\\",
         g_queue_file);
   SendHeartbeat();
   // No accepted heartbeat yet (API down, 5xx): the account may not exist, so no backfill;
   // the timer retries the heartbeat and the scan starts once it succeeds.
   if(g_stopped || !g_heartbeat_ok)
      return true;
   CollectNewDeals(OverlapStart(STARTUP_RESCAN_SECONDS));
   FlushQueue();
   if(!g_candles_backfilled)
      BackfillMarketCandles();
   PushMarketSnapshot();
   PushOpenPositions();
   g_last_sync_local = TimeLocal();
   return true;
  }

//+------------------------------------------------------------------+
//| Event handlers                                                   |
//+------------------------------------------------------------------+
int OnInit()
  {
   ResetState();
   if(!ValidateInputs())
      return INIT_PARAMETERS_INCORRECT;
   if(!EventSetTimer(IDLE_COMMAND_POLL_SECONDS))
     {
      Print("TradingJournalBridge: cannot start the timer (error ", GetLastError(), ").");
      return INIT_FAILED;
     }
   if(!Startup())
      Print("TradingJournalBridge: waiting for the terminal to connect to a trade account (retry every ",
            IDLE_COMMAND_POLL_SECONDS, " s).");
   return INIT_SUCCEEDED;
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   Comment("");
  }

void OnTimer()
  {
   if(g_stopped)
      return;
   if(g_started && (AccountInfoInteger(ACCOUNT_LOGIN) != g_login ||
                    AccountInfoString(ACCOUNT_SERVER) != g_server))
     {
      // Another account: start over with its own queue file and high-water mark.
      g_started = false;
      g_heartbeat_ok = false;
      g_candles_backfilled = false;
      g_last_heartbeat_local = 0;
      g_last_sync_local = 0;
      g_recent_count = 0;
      ArrayResize(g_recent_tickets, 0);
      ArrayResize(g_recent_times, 0);
     }
   if(!g_started)
     {
      Startup();
      return;
     }
   datetime now_local = TimeLocal();
   if(g_last_heartbeat_local == 0 || now_local - g_last_heartbeat_local >= HEARTBEAT_SECONDS)
      SendHeartbeat();
   if(!g_heartbeat_ok)
      return;
   if(g_last_sync_local == 0 || now_local - g_last_sync_local >= HEARTBEAT_SECONDS)
     {
      g_last_sync_local = now_local;
      // Also catches deals whose DEAL_ADD event arrived before the history had them.
      CollectNewDeals(OverlapStart(SCAN_OVERLAP_SECONDS));
      FlushQueue();
      if(!g_candles_backfilled)
         BackfillMarketCandles();
      PushMarketSnapshot();
      PushOpenPositions();
     }
   PollAndExecuteCommand();
  }

// A new deal: re-scan the history from the high-water mark (the scan reads the deal's fields
// through HistorySelect/HistoryDealGet*), queue it in the file first, then try to send.
void OnTradeTransaction(const MqlTradeTransaction &trans,
                        const MqlTradeRequest &request,
                        const MqlTradeResult &result)
  {
   if(trans.type != TRADE_TRANSACTION_DEAL_ADD)
      return;
   if(!g_started || g_stopped || !g_heartbeat_ok)
      return;
   if(AccountInfoInteger(ACCOUNT_LOGIN) != g_login || AccountInfoString(ACCOUNT_SERVER) != g_server)
      return;   // account switched: the timer restarts with its own queue
   CollectNewDeals(OverlapStart(SCAN_OVERLAP_SECONDS));
   FlushQueue();
  }
//+------------------------------------------------------------------+
