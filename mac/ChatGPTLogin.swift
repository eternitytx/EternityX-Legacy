// One-shot loopback receiver for personal self-hosted Recall. No tokens or files.
import AppKit
import Foundation
import Darwin

enum Failure: Error { case invalid }
final class RefuseRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}

func bridge(_ data: [String:Any]) async throws -> [String:Any] {
    guard let origin = Bundle.main.object(forInfoDictionaryKey:"RecallOrigin") as? String,
          let url = URL(string:origin+"/studio/chatgpt-bridge"), url.scheme=="https" else { throw Failure.invalid }
    let config = URLSessionConfiguration.ephemeral
    config.httpCookieStorage=nil
    config.urlCredentialStorage=nil
    config.urlCache=nil
    config.timeoutIntervalForResource=15
    let session=URLSession(configuration:config,delegate:RefuseRedirects(),delegateQueue:nil)
    defer { session.invalidateAndCancel() }
    var req=URLRequest(url:url)
    req.httpMethod="POST"
    req.setValue("application/json",forHTTPHeaderField:"Content-Type")
    req.httpBody=try JSONSerialization.data(withJSONObject:data)
    let (result,response)=try await session.data(for:req)
    guard (response as? HTTPURLResponse)?.statusCode==200, result.count<16384,
          let obj=try JSONSerialization.jsonObject(with:result) as? [String:Any] else { throw Failure.invalid }
    return obj
}

func listener() throws -> (Int32,Int) {
    let fd=socket(AF_INET,SOCK_STREAM,0)
    guard fd>=0 else { throw Failure.invalid }
    var addr=sockaddr_in()
    var len=socklen_t(MemoryLayout<sockaddr_in>.size)
    addr.sin_len=UInt8(len)
    addr.sin_family=sa_family_t(AF_INET)
    addr.sin_addr.s_addr=inet_addr("127.0.0.1")
    let ok=withUnsafeMutablePointer(to:&addr) { ptr in
        ptr.withMemoryRebound(to:sockaddr.self,capacity:1) {
            bind(fd,$0,len)==0 && listen(fd,4)==0 && getsockname(fd,$0,&len)==0
        }
    }
    guard ok else { close(fd); throw Failure.invalid }
    return (fd,Int(UInt16(bigEndian:addr.sin_port)))
}

func query(_ url: URL) -> [String:String]? {
    var data=[String:String]()
    for item in URLComponents(url:url,resolvingAgainstBaseURL:false)?.queryItems ?? [] {
        guard let v=item.value, data[item.name]==nil else { return nil }
        data[item.name]=v
    }
    return data
}

func readCallback(_ fd:Int32, _ port:Int, _ state:String) -> [String:String]? {
    var timeout=timeval(tv_sec:2,tv_usec:0)
    setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,socklen_t(MemoryLayout.size(ofValue:timeout)))
    var bytes=[UInt8](repeating:0,count:2048), raw=Data()
    while raw.count<16384 {
        let n=recv(fd,&bytes,2048,0)
        if n<=0 { return nil }
        raw.append(contentsOf:bytes.prefix(n))
        if raw.range(of:Data("\r\n\r\n".utf8)) != nil { break }
    }
    let lines=String(decoding:raw,as:UTF8.self).components(separatedBy:"\r\n")
    let parts=lines[0].split(separator:" ")
    guard parts.count==3, parts[0]=="GET", parts[1].hasPrefix("/auth/callback?"),
          lines.map({$0.lowercased()}).filter({$0.hasPrefix("host:")})==["host: 127.0.0.1:\(port)"],
          let url=URL(string:"http://127.0.0.1:\(port)"+parts[1]),
          let args=query(url),args["state"]==state,
          (args["code"] != nil) != (args["error"] != nil) else { return nil }
    return args.filter{["state","client_id","code","error"].contains($0.key)}
}

func receive(_ fd:Int32,_ port:Int,_ state:String) throws -> [String:String] {
    let end=ProcessInfo.processInfo.systemUptime+300
    var event=pollfd(fd:fd,events:Int16(POLLIN),revents:0)
    while ProcessInfo.processInfo.systemUptime<end {
        if poll(&event,1,500)<=0 { continue }
        let client=accept(fd,nil,nil)
        if client<0 { continue }
        defer { close(client) }
        let result=readCallback(client,port,state)
        let reply="HTTP/1.1 "+(result==nil ? "400 Bad Request" : "200 OK")+"\r\nConnection: close\r\nCache-Control: no-store\r\nContent-Security-Policy: default-src 'none'\r\nReferrer-Policy: no-referrer\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"+(result==nil ? "无效请求" : "已收到回调，请返回 Recall 查看登录结果。")
        _=reply.withCString { send(client,$0,strlen($0),0) }
        if let args=result { return args }
    }
    throw Failure.invalid
}

@MainActor final class App: NSObject, NSApplicationDelegate {
    var generation=0
    func applicationDidFinishLaunching(_ note:Notification) {
        DispatchQueue.main.asyncAfter(deadline:.now()+1) {
            if self.generation==0 { NSApp.terminate(nil) }
        }
    }
    func application(_ app:NSApplication,open urls:[URL]) {
        guard let url=urls.first,url.scheme=="recall-chatgpt",url.host=="login",
              url.path.range(of:"^/[A-Za-z0-9_-]{43}$",options:.regularExpression) != nil else { return }
        generation+=1
        let current=generation
        Task {
            do {
                let (fd,port)=try listener()
                defer { close(fd) }
                let initData=try await bridge(["proof":String(url.path.dropFirst()),"port":port])
                guard current==generation else { return }
                guard let value=initData["url"] as? String,let dest=URL(string:value),
                      value.hasPrefix("https://auth.openai.com/api/accounts/authorize?"),
                      let args=query(dest),let state=args["state"],let proof=initData["proof"] as? String,
                      args["redirect_uri"]=="http://127.0.0.1:\(port)/auth/callback",
                      NSWorkspace.shared.open(dest) else { throw Failure.invalid }
                var data=try await Task.detached { try receive(fd,port,state) }.value
                guard current==generation else { return }
                data["proof"]=proof
                _=try await bridge(data)
            } catch {
                guard current==generation else { return }
                let alert=NSAlert()
                alert.messageText="ChatGPT 登录未完成"
                alert.informativeText="请返回 Recall 重新发起登录，确认当前使用的助手与服务器匹配。"
                alert.runModal()
            }
            if current==generation { NSApp.terminate(nil) }
        }
    }
}

@main struct Main {
    @MainActor static func main() {
        signal(SIGPIPE,SIG_IGN)
        let delegate=App()
        NSApplication.shared.delegate=delegate
        withExtendedLifetime(delegate) { NSApp.run() }
    }
}
