local cjson = require("cjson.safe")
local client = require("resty.websocket.client")
local semaphore = require("ngx.semaphore")
local server = require("resty.websocket.server")

local UPSTREAM = "ws://127.0.0.1:8124/api/websocket"
local CLIENT_MAX_PAYLOAD = 64 * 1024
local UPSTREAM_MAX_PAYLOAD = 32 * 1024 * 1024
local MAX_FRAGMENTS = 1024
local SOCKET_TIMEOUT = 60 * 1000
local TEMPLATE_TIMEOUT = 10

local ALLOWED = {
  ["calendar/event/subscribe"] = true,
  ["config/area_registry/list"] = true,
  ["config/device_registry/list"] = true,
  ["config/entity_registry/get"] = true,
  ["config/entity_registry/list"] = true,
  ["config/floor_registry/list"] = true,
  ["config/label_registry/list"] = true,
  ["config_entries/get"] = true,
  ["energy/fossil_energy_consumption"] = true,
  ["energy/get_prefs"] = true,
  ["energy/info"] = true,
  ["energy/solar_forecast"] = true,
  ["entity/source"] = true,
  ["get_config"] = true,
  ["get_services"] = true,
  ["get_states"] = true,
  ["history/history_during_period"] = true,
  ["logbook/get_events"] = true,
  ["manifest/list"] = true,
  ["ping"] = true,
  ["recorder/get_statistics_metadata"] = true,
  ["recorder/list_statistic_ids"] = true,
  ["recorder/statistic_during_period"] = true,
  ["recorder/statistics_during_period"] = true,
  ["render_template"] = true,
  ["repairs/list_issues"] = true,
  ["search/related"] = true,
  ["supported_features"] = true,
  ["todo/item/subscribe"] = true,
  ["unsubscribe_events"] = true,
  ["weather/subscribe_forecast"] = true,
}

cjson.decode_array_with_array_mt(true)
cjson.decode_invalid_numbers(false)
cjson.encode_escape_forward_slash(false)

local function is_timeout(err)
  return err ~= nil and string.find(err, "first 2 bytes: timeout", 1, true) ~= nil
end

local function locked(ws)
  local lock = semaphore.new(1)
  return function(method, ...)
    local ok, err = lock:wait(SOCKET_TIMEOUT / 1000)
    if not ok then
      return nil, err
    end
    local bytes, send_err = ws[method](ws, ...)
    lock:post(1)
    return bytes, send_err
  end
end

local function check(msg)
  if type(msg) ~= "table" or getmetatable(msg) == cjson.array_mt then
    return nil, "message is not a JSON object"
  end
  if type(msg.id) ~= "number" then
    return nil, "message has no numeric id"
  end
  if type(msg.type) ~= "string" or not ALLOWED[msg.type] then
    return nil, "ha-readonly-proxy does not allow " .. tostring(msg.type)
  end
  if msg.type == "render_template" then
    if not (type(msg.timeout) == "number" and msg.timeout > 0 and msg.timeout <= TEMPLATE_TIMEOUT) then
      msg.timeout = TEMPLATE_TIMEOUT
    end
  elseif msg.type == "history/history_during_period" then
    if type(msg.entity_ids) ~= "table" or #msg.entity_ids == 0 then
      return nil, "ha-readonly-proxy requires entity_ids"
    end
  end
  return msg
end

local function denial(msg, reason)
  local id = type(msg) == "table" and type(msg.id) == "number" and msg.id or nil
  return cjson.encode({
    id = id,
    type = "result",
    success = false,
    error = { code = "unauthorized", message = reason },
  })
end

local function recv_json(ws)
  local data, typ, err = ws:recv_frame()
  if typ ~= "text" then
    return nil, err or ("unexpected " .. tostring(typ) .. " frame")
  end
  local msg = cjson.decode(data)
  if type(msg) ~= "table" then
    return nil, "invalid JSON"
  end
  return msg, data
end

-- Re-encode what was parsed instead of forwarding the raw frame, so Home Assistant sees exactly what was checked.
local function forward(text, to_client, to_upstream)
  local decoded = cjson.decode(text)
  if type(decoded) ~= "table" then
    return to_client("send_text", denial(nil, "invalid JSON"))
  end
  local batch = getmetatable(decoded) == cjson.array_mt and decoded or { decoded }
  local allowed = setmetatable({}, cjson.array_mt)
  for _, msg in ipairs(batch) do
    local checked, reason = check(msg)
    if checked then
      allowed[#allowed + 1] = checked
    else
      ngx.log(ngx.WARN, "blocked websocket message: ", reason)
      local ok, err = to_client("send_text", denial(msg, reason))
      if not ok then
        return nil, err
      end
    end
  end
  if #allowed == 0 then
    return true
  end
  local payload, err = cjson.encode(#allowed == 1 and allowed[1] or allowed)
  if not payload then
    return to_client("send_text", denial(nil, "could not encode message: " .. tostring(err)))
  end
  return to_upstream("send_text", payload)
end

local function pump(side, ws, pong, max_payload, on_text)
  local chunks, size
  while true do
    local data, typ, err = ws:recv_frame()
    if not typ then
      if not is_timeout(err) then
        return side, err
      end
    elseif typ == "ping" then
      pong("send_pong", data)
    elseif typ == "close" then
      return side, "closed"
    elseif typ == "binary" then
      return nil, side .. " sent a binary message"
    elseif typ == "text" or typ == "continuation" then
      local msg
      if typ == "text" then
        if chunks then
          return nil, side .. " sent interleaved text frame"
        end
        if err == "again" then
          chunks, size = { data }, #data
        else
          msg = data
        end
      else
        if not chunks then
          return nil, side .. " sent unexpected continuation frame"
        end
        if #chunks >= MAX_FRAGMENTS then
          return nil, side .. " fragmented message has too many frames"
        end
        size = size + #data
        if size > max_payload then
          return nil, side .. " fragmented message too large"
        end
        chunks[#chunks + 1] = data
        if err ~= "again" then
          msg = table.concat(chunks)
          chunks, size = nil, nil
        end
      end
      if msg then
        local ok, send_err, closed = on_text(msg)
        if not ok then
          return closed, send_err
        end
      end
    end
  end
end

local function fail(downstream, upstream, message)
  ngx.log(ngx.WARN, "websocket handshake failed: ", message)
  downstream:send_text(cjson.encode({ type = "auth_invalid", message = message }))
  downstream:send_close(1011)
  if upstream then
    upstream:close()
  end
end

local _M = {}

function _M.run()
  local downstream, err = server:new({
    timeout = SOCKET_TIMEOUT,
    max_recv_len = CLIENT_MAX_PAYLOAD,
    max_send_len = UPSTREAM_MAX_PAYLOAD,
  })
  if not downstream then
    ngx.log(ngx.WARN, "websocket upgrade failed: ", err)
    return ngx.exit(ngx.HTTP_BAD_REQUEST)
  end

  local upstream = client:new({ timeout = SOCKET_TIMEOUT, max_payload_len = UPSTREAM_MAX_PAYLOAD })
  local ok, connect_err = upstream:connect(UPSTREAM)
  if not ok then
    return fail(downstream, nil, "cannot reach Home Assistant: " .. tostring(connect_err))
  end

  local hello, hello_raw = recv_json(upstream)
  if not hello or hello.type ~= "auth_required" then
    return fail(downstream, upstream, "unexpected greeting from Home Assistant")
  end
  downstream:send_text(hello_raw)

  local auth = recv_json(downstream)
  if not auth or auth.type ~= "auth" then
    return fail(downstream, upstream, "expected an auth message")
  end
  upstream:send_text(cjson.encode({ type = "auth", access_token = os.getenv("HA_TOKEN") }))
  local result, result_raw = recv_json(upstream)
  if not result or result.type ~= "auth_ok" then
    return fail(downstream, upstream, "Home Assistant rejected the proxy's token")
  end
  downstream:send_text(result_raw)

  local to_client = locked(downstream)
  local to_upstream = locked(upstream)
  local upstream_thread = ngx.thread.spawn(pump, "upstream", upstream, to_upstream, UPSTREAM_MAX_PAYLOAD, function(msg)
    local ok, send_err = to_client("send_text", msg)
    return ok, send_err, "client"
  end)
  local client_thread = ngx.thread.spawn(pump, "client", downstream, to_client, CLIENT_MAX_PAYLOAD, function(msg)
    return forward(msg, to_client, to_upstream)
  end)
  local _, closed, reason = ngx.thread.wait(upstream_thread, client_thread)
  ngx.thread.kill(upstream_thread)
  ngx.thread.kill(client_thread)
  ngx.log(ngx.INFO, "websocket session ended: ", tostring(closed), " ", tostring(reason))

  if closed ~= "client" then
    downstream:send_close()
  end
  upstream:close()
end

return _M
