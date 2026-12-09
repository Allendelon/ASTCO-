# CadBridge for SketchUp: localhost listener that runs Ruby scripts on the UI thread.
# Copy to the SketchUp Plugins folder and restart SketchUp.
require 'socket'
require 'json'
require 'stringio'
require 'fileutils'

module CadBridge
  PORT = 47822
  @jobs = Queue.new

  def self.token
    return ENV['CADBRIDGE_TOKEN'].strip if ENV['CADBRIDGE_TOKEN'] && !ENV['CADBRIDGE_TOKEN'].empty?
    home = ENV['CADBRIDGE_HOME'] || File.join(Dir.home, '.cadbridge')
    File.read(File.join(home, 'token')).strip
  rescue StandardError
    ''
  end

  def self.same?(a, b)
    return false unless a.bytesize == b.bytesize
    diff = 0
    a.bytes.zip(b.bytes) { |x, y| diff |= x ^ y }
    diff.zero?
  end

  # Runs on the UI thread.
  def self.run(code, mode)
    out = StringIO.new
    old = $stdout
    $stdout = out
    model = Sketchup.active_model
    model.start_operation('CadBridge', true) if mode == 'modify'
    begin
      value = eval(code, TOPLEVEL_BINDING, '<cadbridge>')
      model.commit_operation if mode == 'modify'
      { ok: true, result: value.respond_to?(:to_json) ? value : value.to_s, stdout: out.string }
    rescue Exception => e # scripts must not take SketchUp down
      model.abort_operation if mode == 'modify'
      { ok: false, error: "#{e.class}: #{e.message}", traceback: e.backtrace.first(15).join("\n"),
        stdout: out.string }
    ensure
      $stdout = old
    end
  end

  def self.handle(conn)
    line = conn.gets
    req = JSON.parse(line.to_s)
    return unless req.is_a?(Hash)
    unless same?(req['token'].to_s, token)
      conn.puts({ ok: false, error: 'bad token' }.to_json)
      return
    end
    if req['op'] == 'ping'
      conn.puts({ ok: true, result: { app: 'sketchup', port: PORT, version: Sketchup.version } }.to_json)
    elsif req['op'] == 'exec' && req['code'].is_a?(String)
      mode = req['mode'] == 'modify' ? 'modify' : 'read'
      reply = Queue.new
      @jobs << [req['code'], mode, reply]
      timeout = (req['timeout'] || 60).to_f
      response = begin
        require 'timeout'
        Timeout.timeout(timeout) { reply.pop }
      rescue Timeout::Error
        { ok: false, error: "timed out after #{timeout.to_i}s waiting for SketchUp" }
      end
      conn.puts(response.to_json)
    else
      conn.puts({ ok: false, error: 'bad request' }.to_json)
    end
  rescue JSON::ParserError
    nil
  ensure
    conn.close
  end

  def self.start
    @server = TCPServer.new('127.0.0.1', PORT)
    Thread.new do
      loop do
        conn = @server.accept
        Thread.new(conn) { |c| handle(c) }
      end
    end
    UI.start_timer(0.1, true) do
      until @jobs.empty?
        code, mode, reply = @jobs.pop(true)
        reply << run(code, mode)
      end
    end
  rescue StandardError => e
    puts "CadBridge: cannot listen on 127.0.0.1:#{PORT} (#{e.message})"
  end

  start unless defined?(@server) && @server
end
