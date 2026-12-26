#![cfg(windows)]

use std::{
    io,
    sync::atomic::{AtomicUsize, Ordering},
    time::Duration,
};

use ciborium::Value;
use ghrah_kernel_rs::framing::{Frame, MAX_FRAME_BYTES, Meta, encode, read_with_clock};
use tokio::{
    io::AsyncWriteExt,
    net::windows::named_pipe::{ClientOptions, NamedPipeClient, NamedPipeServer, ServerOptions},
    time::timeout,
};

async fn pipe_pair() -> (NamedPipeServer, NamedPipeClient) {
    static NEXT_PIPE: AtomicUsize = AtomicUsize::new(0);
    let name = format!(
        r"\\.\pipe\ghrah-e1-test-{}-{}",
        std::process::id(),
        NEXT_PIPE.fetch_add(1, Ordering::Relaxed),
    );
    let server = ServerOptions::new()
        .first_pipe_instance(true)
        .reject_remote_clients(true)
        .create(&name)
        .unwrap();
    let client = ClientOptions::new().open(&name).unwrap();
    server.connect().await.unwrap();
    (server, client)
}

#[tokio::test(flavor = "current_thread")]
async fn exchanges_maximum_length_frame_over_byte_pipe() {
    timeout(Duration::from_secs(10), async {
        let (mut server, mut client) = pipe_pair().await;
        let mut request = Frame::new("request", 42, Meta::new(), Value::Bytes(vec![0xa5; 65_000]));
        let initial_size = encode(&request).unwrap().len();
        let payload = vec![0xa5; 65_000 + MAX_FRAME_BYTES + 4 - initial_size];
        request.opaque_payload = Value::Bytes(payload.clone());
        let encoded = encode(&request).unwrap();
        assert_eq!(encoded.len(), 4 + MAX_FRAME_BYTES);

        let send = async {
            client.write_all(&encoded[..2]).await.unwrap();
            tokio::task::yield_now().await;
            client.write_all(&encoded[2..]).await.unwrap();
            let (reply, _, _) = read_with_clock(&mut client, || 0).await.unwrap();
            assert_eq!(reply.req_id, 42);
            assert_eq!(reply.kind, "response");
        };
        let receive = async {
            let (request, _, _) = read_with_clock(&mut server, || 0).await.unwrap();
            assert_eq!(request.opaque_payload, Value::Bytes(payload));
            let reply = Frame::new("response", request.req_id, Meta::new(), Value::Null);
            server.write_all(&encode(&reply).unwrap()).await.unwrap();
        };
        tokio::join!(send, receive);
    })
    .await
    .unwrap();
}

#[tokio::test(flavor = "current_thread")]
async fn rejects_oversize_and_incomplete_frames_over_byte_pipe() {
    timeout(Duration::from_secs(10), async {
        let (mut server, mut client) = pipe_pair().await;
        client.write_u32(MAX_FRAME_BYTES as u32 + 1).await.unwrap();
        assert_eq!(
            read_with_clock(&mut server, || 0).await.unwrap_err().kind(),
            io::ErrorKind::InvalidData,
        );

        let (mut server, mut client) = pipe_pair().await;
        client.write_u32(10).await.unwrap();
        client.write_all(b"abc").await.unwrap();
        drop(client);
        assert_eq!(
            read_with_clock(&mut server, || 0).await.unwrap_err().kind(),
            io::ErrorKind::UnexpectedEof,
        );
    })
    .await
    .unwrap();
}
