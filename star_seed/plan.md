## Star Seed plan

# Why does it take so long to start?

# World Gen
- make world infinite, 
- chunk load/unload
- more complex world gen
- erosion, holes.  nice option but not needed yet.  
# game
- make it some kind of playable game

# intro
- land/crash

# players
- make it easier to have a given number.  
- move gameconfig.  add more custom overlay options

# tech tree
- flesh out the tech tree.  
- add units.  
- make ths more rts like, select, move, task  
# iOS app (paused 2026-12-30)
Done: `play --lan` (listens on the network; /config gives the page its
peers at the host it reached), touch controls in the page (`?touch=1`),
and `ios/`: a SwiftUI app (connect screen, recent hosts, the page full
screen in a WKWebView). The Swift type-checks; the iOS platform and
simulator are now installed in Xcode.
Not done: no build has been signed or installed yet. To pick it up:
- Xcode > Settings > Accounts: sign in again (the saved login was
  rejected); see whether the paid team shows, else use the Personal Team.
- Unlock the phone (iPhone15,4 on iOS 27.2.1), trust the Mac, turn on
  Developer Mode. Xcode 26.6 may be too old for iOS 27: update it if the
  install says so.
- Build: in `ios/`, `xcodebuild -scheme StarSeed -destination 'id=<udid>'
  -allowProvisioningUpdates -allowProvisioningDeviceRegistration
  DEVELOPMENT_TEAM=<team> PRODUCT_BUNDLE_IDENTIFIER=<unique id>`, then
  `xcrun devicectl device install app`; or open the project in Xcode,
  pick the team and run.
- On the phone: trust the developer profile (Settings > General > VPN &
  Device Management), and allow local network access.
- Then try the touch controls on a real screen; they've only been seen
  in a desktop browser at phone size.
