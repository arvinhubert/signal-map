import Foundation
import CoreWLAN

// path-loss distance: d = 10^((ref - rssi) / (10 * n)), ref=-40 @1m, n=3.5
func dist(_ rssi: Int) -> Double {
    let d = pow(10.0, (Double(-40 - rssi)) / (10.0 * 3.5))
    return (d * 10).rounded() / 10
}

var arr: [[String: Any]] = []
if let iface = CWWiFiClient.shared().interface() {
    if let nets = try? iface.scanForNetworks(withSSID: nil) {
        var seen: [Int: (ssid: String, ch: Int, rssi: Int)] = [:]
        for n in nets {
            let ch = n.wlanChannel?.channelNumber ?? 0
            let r = Int(n.rssiValue)
            let s = n.ssid ?? "<hidden>"
            if seen[ch] == nil || r < seen[ch]!.rssi { seen[ch] = (s, ch, r) }
        }
        for (ch, v) in seen {
            arr.append(["ch": ch, "ssid": v.ssid, "rssi": v.rssi, "dist": dist(v.rssi)])
        }
        arr.sort { ($0["rssi"] as! Int) < ($1["rssi"] as! Int) }
    }
}
let out: [String: Any] = ["ts": Int(Date().timeIntervalSince1970), "aps": arr]
print(String(data: try! JSONSerialization.data(withJSONObject: out), encoding: .utf8)!)
