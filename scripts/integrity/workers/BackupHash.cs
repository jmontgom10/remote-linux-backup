// One read-only worker serves both direct execution and the PowerShell adapter.
// Target the built-in .NET Framework compiler (C# 5). No package downloads.
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Microsoft.Win32.SafeHandles;

public static partial class BackupHash {
    [StructLayout(LayoutKind.Sequential)]
    struct Basic {
        public long Created, Accessed, Written, Changed;
        public uint Attributes;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct Info {
        public uint Attributes, CreatedLow, CreatedHigh, AccessLow, AccessHigh,
                    WrittenLow, WrittenHigh, Volume, SizeHigh, SizeLow, Links, High, Low;
    }
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool GetFileInformationByHandleEx(SafeFileHandle file, int kind,
                                                     out Basic result, int size);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool GetFileInformationByHandle(SafeFileHandle file, out Info result);

    // Read identity from the open handle. Exclude access time because our own
    // read can advance it. Reopening the path detects atomic replacement.
    static string Stamp(FileStream stream) {
        Basic b;
        Info i;
        if (!GetFileInformationByHandleEx(stream.SafeFileHandle,0,out b,Marshal.SizeOf(typeof(Basic)))
            || !GetFileInformationByHandle(stream.SafeFileHandle,out i))
            throw new IOException("Metadata unavailable");
        return String.Format("{0:X16}{1:X16}{2:X16}{3:X16}{4:X8}{5:X8}{6:X8}",
                              b.Created,b.Written,b.Changed,stream.Length,i.Volume,i.High,i.Low);
    }

    static FileStream Open(string path) {
        // Reject devices, streams and redirected paths. Source paths are
        // constructed by the trusted controller and never parsed as commands.
        if (path.Length<4 || path[1]!=':' || path[2]!='\\' || path.IndexOf(':',2)>=0
            || Path.GetFullPath(path)!=path) throw new ArgumentException();
        for (string part=path; part!=null; part=Path.GetDirectoryName(part))
            if ((File.GetAttributes(part) & FileAttributes.ReparsePoint)!=0)
                throw new UnauthorizedAccessException();
        return new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete);
    }

    static void Process(string path, int index, bool hash) {
        try {
            using (FileStream f=Open(path)) {
                string before=Stamp(f);
                if (!hash) {
                    Console.WriteLine("M {0} {1}",index,before);
                    return;
                }
                using (SHA256 sha=SHA256.Create()) {
                    byte[] buffer=new byte[262144];
                    long total=0;
                    var watch=System.Diagnostics.Stopwatch.StartNew();
                    int count;
                    while ((count=f.Read(buffer,0,buffer.Length))>0) {
                        sha.TransformBlock(buffer,0,count,buffer,0);
                        total+=count;
                        if (watch.ElapsedMilliseconds>=1000) {
                            Console.WriteLine("P {0} {1}",index,total);
                            watch.Restart();
                        }
                    }
                    sha.TransformFinalBlock(buffer,0,0);
                    string after=Stamp(f);
                    using (FileStream again=Open(path)) {
                        if (total!=f.Length || after!=Stamp(again) || before!=after) {
                            Console.WriteLine("E {0} changed",index);
                            return;
                        }
                    }
                    Console.WriteLine("H {0} {1} {2} {3}",index,before,after,
                                      BitConverter.ToString(sha.Hash).Replace("-",""));
                }
            }
        } catch (FileNotFoundException) { Console.WriteLine("E {0} missing",index); }
          catch (DirectoryNotFoundException) { Console.WriteLine("E {0} missing",index); }
          catch (IOException ex) {
            int code=ex.HResult & 65535;
            if (code!=32 && code!=33) throw;
            Console.WriteLine("E {0} locked",index);
        }
    }

    // One bounded batch per process. Keep stdin open after the request so a
    // lost SSH session can stop readers even before the independent deadline.
    public static int Main(string[] args) {
        try {
            if (args.Length!=2 || (args[0]!="hash" && args[0]!="metadata")) return 2;
            int workers=int.Parse(args[1]);
            bool hash=args[0]=="hash";
            if (workers<1 || workers>4) return 2;
            using (var timer=new Timer(_=>Environment.Exit(124),null,hash?3600000:90000,-1)) {
                string line=Console.ReadLine();
                if (line==null || line.Length>=65536) return 2;
                string[] paths=new JavaScriptSerializer().Deserialize<string[]>(
                    Encoding.UTF8.GetString(Convert.FromBase64String(line)));
                if (paths.Length<1 || paths.Length>(hash?100:250)) return 2;
                var disconnect=new Thread(()=>{ Console.ReadLine(); Environment.Exit(125); });
                disconnect.IsBackground=true;
                disconnect.Start();
                Parallel.For(0,paths.Length,new ParallelOptions { MaxDegreeOfParallelism=workers },
                             i=>Process(paths[i],i,hash));
                return 0;
            }
        } catch (Exception) { return 1; }
    }
}
