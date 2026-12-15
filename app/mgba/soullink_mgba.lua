-- SoulLink-Tracker: Brücke für mGBA (ab 0.10)
-- In mGBA: Werkzeuge → Skripting … → Datei → Skript laden … → diese Datei wählen.
-- Das Skript öffnet einen kleinen Server nur auf diesem PC (127.0.0.1, Port 45990–45999).
-- Der Tracker fragt darüber Speicherbereiche ab. Geschrieben wird nur auf ausdrücklichen Knopfdruck im Tracker
-- (z. B. „999 Sonderbonbons“).
--
-- Anfrage: 8 Bytes = Adresse (u32, little endian) + Länge (u32)
-- Antwort: genau <Länge> Bytes. Adresse 0xFFFFFFFF liefert den Spielcode (4 Zeichen) + 4 Null-Bytes.
-- Adresse 0xFFFFFFFD: Skript-Version („SLv2“ + 4 Null-Bytes).
-- Adresse 0xFFFFFFFE, Länge n: danach folgen 4 Bytes Zieladresse und n Bytes Daten -> schreiben, Antwort 1 Byte (1 = ok).

local server, port = nil, nil
local clients = {}
local MAXLEN = 0x40000

local function u32(s, i)
  local a, b, c, d = s:byte(i, i + 3)
  return a + b * 0x100 + c * 0x10000 + d * 0x1000000
end

local function handle(id)
  local c = clients[id]
  if not c then return end
  while true do
    local data, err = c.sock:receive(4096)
    if data then
      c.buf = c.buf .. data
    else
      if err ~= socket.ERRORS.AGAIN then
        c.sock:close()
        clients[id] = nil
        return
      end
      break
    end
  end
  while #c.buf >= 8 do
    local addr, len = u32(c.buf, 1), u32(c.buf, 5)
    if addr == 0xFFFFFFFE and #c.buf < 12 + len then break end   -- Schreibauftrag noch nicht vollständig da
    c.buf = c.buf:sub(9)
    local out
    if addr == 0xFFFFFFFD then
      out = "SLv2" .. string.rep("\0", 4)
    elseif addr == 0xFFFFFFFE then
      local target = u32(c.buf, 1)
      local data = c.buf:sub(5, 4 + len)
      c.buf = c.buf:sub(5 + len)
      local ok = pcall(function()
        for i = 1, #data do emu:write8(target + i - 1, data:byte(i)) end
      end)
      out = ok and "\1" or "\0"
    elseif addr == 0xFFFFFFFF then
      -- Spielcode direkt aus dem ROM-Kopf (0x080000AC) lesen, z. B. „BPED“ = Smaragd DE
      local code = "????"
      if emu then
        local ok, r = pcall(function() return emu:readRange(0x080000AC, 4) end)
        if ok and r and #r == 4 then
          code = r
        else
          local ok2, r2 = pcall(function() return emu:getGameCode() end)
          if ok2 and r2 then code = (r2:gsub("^AGB%-", "") .. "????"):sub(1, 4) end
        end
      end
      out = code .. string.rep("\0", 4)
    elseif len > 0 and len <= MAXLEN and emu then
      local ok, r = pcall(function() return emu:readRange(addr, len) end)
      if ok and r and #r == len then
        out = r
      else
        out = string.rep("\0", len)
      end
    else
      out = string.rep("\0", math.min(len, MAXLEN))
    end
    c.sock:send(out)
  end
end

local function accept()
  local sock, err = server:accept()
  if not sock then return end
  local id = tostring(sock)
  clients[id] = { sock = sock, buf = "" }
  sock:add("received", function() handle(id) end)
  sock:add("error", function()
    if clients[id] then clients[id].sock:close(); clients[id] = nil end
  end)
end

for p = 45990, 45999 do
  local s = socket.bind("127.0.0.1", p)
  if s then
    local ok = s:listen()
    if ok then
      server, port = s, p
      break
    end
    s:close()
  end
end

if server then
  server:add("received", accept)
  console:log("SoulLink-Brücke läuft auf Port " .. port .. ". Fenster darf offen bleiben – Tracker jetzt starten.")
else
  console:error("SoulLink-Brücke: kein freier Port zwischen 45990 und 45999 gefunden.")
end
