/**
 * Plain-language description of a ClamAV detection, taken from the category in
 * its name (for example "Win.Ransomware.Locky-1"). It describes what that kind
 * of malware usually does, not what this particular sample was analysed to do.
 */

export interface ThreatInfo {
  type: string;
  impact: string;
  advice: string;
}

const REMOVE = "Do not open it. Delete the file and tell your IT administrator.";
const CHANGE_PASSWORDS =
  "Do not open it. If it was opened before, change your passwords from another device and tell your IT administrator.";

const TEST: ThreatInfo = {
  type: "Antivirus test file",
  impact:
    "Harmless. EICAR is a standard text used to check that a virus scanner is working.",
  advice: "No action needed apart from deleting it after the test.",
};

const UNKNOWN: ThreatInfo = {
  type: "Malware",
  impact:
    "Harmful software that may damage files, steal data or let someone control the computer.",
  advice: REMOVE,
};

const CATEGORIES: Record<string, ThreatInfo> = {
  test: TEST,
  ransomware: {
    type: "Ransomware",
    impact: "Can lock or encrypt your files and demand payment to get them back.",
    advice:
      "Do not open it. If it was opened before, disconnect from the network and tell your IT administrator at once.",
  },
  trojan: {
    type: "Trojan",
    impact:
      "Pretends to be a normal file, then runs hidden actions such as stealing data or installing other malware.",
    advice: REMOVE,
  },
  worm: {
    type: "Worm",
    impact: "Spreads by itself to other computers on the same network.",
    advice:
      "Do not open it. If it was opened before, disconnect from the network and tell your IT administrator.",
  },
  virus: {
    type: "Virus",
    impact: "Copies itself into other files and can corrupt or delete them.",
    advice: REMOVE,
  },
  spyware: {
    type: "Spyware",
    impact: "Secretly watches what you do and sends the information to others.",
    advice: CHANGE_PASSWORDS,
  },
  infostealer: {
    type: "Information stealer",
    impact: "Collects saved passwords, browser data and documents.",
    advice: CHANGE_PASSWORDS,
  },
  keylogger: {
    type: "Keylogger",
    impact: "Records what you type, including passwords.",
    advice: CHANGE_PASSWORDS,
  },
  backdoor: {
    type: "Backdoor",
    impact: "Gives an attacker hidden remote access to the computer.",
    advice: CHANGE_PASSWORDS,
  },
  downloader: {
    type: "Downloader",
    impact: "Downloads and installs more malware after it is opened.",
    advice: REMOVE,
  },
  dropper: {
    type: "Dropper",
    impact: "Carries other malware inside it and installs it when opened.",
    advice: REMOVE,
  },
  loader: {
    type: "Loader",
    impact: "Starts other malware on the computer without being noticed.",
    advice: REMOVE,
  },
  exploit: {
    type: "Exploit",
    impact:
      "Abuses a weakness in an application, such as a PDF or Office reader, to run harmful code.",
    advice: "Do not open it. Delete the file and keep your applications updated.",
  },
  phishing: {
    type: "Phishing",
    impact: "Tries to trick you into giving away passwords or bank details.",
    advice: "Do not click any link in it or enter any details.",
  },
  macro: {
    type: "Macro malware",
    impact: "Runs harmful commands hidden in an Office document.",
    advice: "Do not open it and do not enable macros.",
  },
  adware: {
    type: "Adware",
    impact: "Shows unwanted advertisements and may track your browsing.",
    advice: REMOVE,
  },
  coinminer: {
    type: "Coin miner",
    impact:
      "Uses the computer's power to mine cryptocurrency, making it slow and hot.",
    advice: REMOVE,
  },
  rootkit: {
    type: "Rootkit",
    impact: "Hides deep in the system so that other malware is hard to find.",
    advice: REMOVE,
  },
};

export function describeThreat(signature: string): ThreatInfo {
  const name = signature.toLowerCase();
  if (name.includes("eicar")) return TEST;
  // SafeFile's own harmless demo files (clamav/safefile-demo.ndb).
  const demo = /^safefile\.(\w+)\.demo/.exec(name);
  if (demo && Object.hasOwn(CATEGORIES, demo[1])) {
    const info = CATEGORIES[demo[1]];
    return { ...info, type: `${info.type} (demo simulation, not real malware)` };
  }
  for (const part of name.split(".")) {
    if (part === "containsmacros") return CATEGORIES.macro;
    if (Object.hasOwn(CATEGORIES, part)) return CATEGORIES[part];
  }
  return UNKNOWN;
}
